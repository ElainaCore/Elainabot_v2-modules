"""按自然日累计上游报告的用量。账本与可删除的调用日志分开存储。"""
from __future__ import annotations

import math
import sqlite3
import uuid
from contextlib import closing
from datetime import date
from pathlib import Path

from .policy import AdmissionError


def counts(usage: dict) -> tuple[int, int, int, int]:
    def n(value):
        try:
            return max(0, int(value or 0))
        except (TypeError, ValueError, OverflowError):
            return 0

    inputs = n(usage.get('prompt_tokens') or usage.get('input_tokens') or usage.get('promptTokenCount'))
    outputs = n(usage.get('completion_tokens') or usage.get('output_tokens') or usage.get('candidatesTokenCount'))
    total = n(usage.get('total_tokens') or usage.get('totalTokenCount')) or (inputs + outputs)
    if total and not inputs and not outputs:
        inputs = total
    details = usage.get('prompt_tokens_details') or usage.get('input_tokens_details') or {}
    cached = n((details.get('cached_tokens') if isinstance(details, dict) else 0) or
               usage.get('cachedContentTokenCount') or usage.get('cached_tokens') or usage.get('prompt_cache_hit_tokens'))
    return inputs, outputs, min(inputs, cached), total


def price(provider, model, inputs, outputs, cached=0):
    prices = provider.get('model_settings', {}).get(model, {})
    inp, out = prices.get('input_price'), prices.get('output_price')
    hit = prices.get('cached_price')
    hit = inp if hit is None else hit
    if ((inputs > cached and inp is None) or (outputs and out is None) or
            (cached and hit is None) or not (inputs or outputs)):
        return None
    return ((inputs - cached) * (inp or 0) + cached * (hit or 0) + outputs * (out or 0)) / 1_000_000


# 保留数据库原始调用方，历史记录、在途预留和新请求使用相同归属。
# 旧插件用不同调用方标识分任务，仅登记已知名称，避免误并名称相似的插件。
_COMPANION_TASKS = {
    'ai_companion_' + task: task for task in (
        'review', 'safety_reply', 'context_compression', 'proactive',
        'background', 'reflection', 'slang', 'style_merge',
    )
}


def billing_identity(consumer: str) -> tuple[str, str]:
    if consumer in _COMPANION_TASKS:
        return 'ai_companion', _COMPANION_TASKS[consumer]
    return consumer, 'main'


def matches(rule, entry):
    if not all(not rule.get(k) or rule[k] == entry[k] for k in ('model', 'provider_id', 'key_id')):
        return False
    group, task = billing_identity(entry['plugin'])
    return (
        (not rule.get('plugin') or rule['plugin'] in (group, entry['plugin']))
        and (not rule.get('task') or rule['task'] == task)
    )


def has_limit(config, provider, model, plugin):
    entry = {'provider_id': provider['id'], 'model': model, 'plugin': plugin}
    return bool(provider.get('main_key_daily_limit') or any(
        key.get('enabled') and key.get('daily_limit') for key in provider.get('key_pool', [])
    ) or any(
        (rule['daily_cost'] or rule['daily_tokens']) and matches(rule, entry) for rule in config.get('budgets', [])
    ))


class Ledger:
    def __init__(self, directory: str):
        self.path = Path(directory) / 'usage.sqlite3'
        self.pending: dict[str, dict] = {}
        self.ready = False

    def _open(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(self.path, timeout=3)
        db.row_factory = sqlite3.Row
        if not self.ready:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS daily (
                  date TEXT, provider_id TEXT, key_id TEXT, plugin TEXT, model TEXT, operation TEXT,
                  requests INTEGER, input_tokens INTEGER, output_tokens INTEGER, cached_tokens INTEGER,
                  total_tokens INTEGER, cost REAL, unpriced INTEGER, cache_hits INTEGER,
                  unknown_usage INTEGER NOT NULL DEFAULT 0,
                  PRIMARY KEY(date,provider_id,key_id,plugin,model,operation)
                );
                CREATE TABLE IF NOT EXISTS receipts (id TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS outstanding (
                  date TEXT, provider_id TEXT, key_id TEXT, plugin TEXT, model TEXT,
                  batch_id TEXT, total_tokens INTEGER, cost REAL,
                  PRIMARY KEY(provider_id,key_id,batch_id)
                );
            """)
            with db:
                db.execute('BEGIN IMMEDIATE')
                if 'unknown_usage' not in {column[1] for column in db.execute('PRAGMA table_info(daily)')}:
                    db.execute('ALTER TABLE daily ADD COLUMN unknown_usage INTEGER NOT NULL DEFAULT 0')
            self.ready = True
        return db

    def report(self, start='', end=''):
        start = date.fromisoformat(start).isoformat() if start else '0001-01-01'
        end = date.fromisoformat(end).isoformat() if end else date.today().isoformat()
        if start > end:
            raise ValueError('开始日期应早于或等于结束日期')
        with closing(self._open()) as db:
            result = [dict(r) for r in db.execute(
                'SELECT * FROM daily WHERE date BETWEEN ? AND ? ORDER BY date DESC,provider_id,model,plugin',
                (start, end),
            )]
        for row in result:
            row['plugin_group'], row['task'] = billing_identity(row['plugin'])
        return result

    def retain_batch(self, token, batch_id):
        if token not in self.pending:
            return
        with closing(self._open()) as db, db:
            db.execute('INSERT OR IGNORE INTO outstanding VALUES(:date,:provider_id,:key_id,:plugin,:model,'
                       ':batch_id,:total_tokens,:cost)', self.pending[token] | {
                           'batch_id': batch_id, 'date': date.today().isoformat(),
                       })

    def release_batch(self, provider_id, key_id, batch_id):
        with closing(self._open()) as db, db:
            db.execute('DELETE FROM outstanding WHERE provider_id=? AND key_id=? AND batch_id=?',
                       (provider_id, key_id, batch_id))

    def reserved(self):
        with closing(self._open()) as db:
            return [*self.pending.values(), *[dict(row) for row in db.execute(
                'SELECT * FROM outstanding WHERE date=?', (date.today().isoformat(),),
            )]]

    def reserve(self, provider, key, plugin, model, rules, inputs, outputs, *, fixed_output=False):
        """在同一事件循环内同步校验与预留，不在检查和写入之间让出执行权。"""
        entry = {'provider_id': provider['id'], 'plugin': plugin, 'model': model, 'key_id': key['id']}
        applicable = [r for r in rules if matches(r, entry) and (r['daily_tokens'] or r['daily_cost'])]
        if key.get('daily_limit'):
            applicable.append({'provider_id': provider['id'], 'key_id': key['id'],
                               'daily_tokens': key['daily_limit'], 'daily_cost': 0})
        if not applicable:
            return '', outputs
        today = date.today().isoformat()
        prices = provider.get('model_settings', {}).get(model, {})
        inp, out = prices.get('input_price'), prices.get('output_price')
        # 请求完成前缓存占比未知。准入、并发预留和持久化批次使用同一个输入费用上界。
        input_rate = max(inp or 0, prices.get('cached_price') or 0)
        # 批处理在工作线程结算。单个查询同时读取用量与预留，避免跨越结算事务漏计或重复。
        with closing(self._open()) as db:
            stats = [*self.pending.values(), *(dict(row) for row in db.execute('''
                SELECT provider_id,key_id,plugin,model,total_tokens,cost FROM daily WHERE date=?
                UNION ALL
                SELECT provider_id,key_id,plugin,model,total_tokens,cost FROM outstanding WHERE date=?
            ''', (today, today)))]
        for rule in applicable:
            rows = [r for r in stats if matches(rule, r)]
            reason = 'key_limit' if rule.get('key_id') else 'budget'
            available = None
            if rule['daily_tokens']:
                available = rule['daily_tokens'] - sum(r['total_tokens'] for r in rows) - inputs
            if rule['daily_cost']:
                remaining = rule['daily_cost'] - sum(r['cost'] for r in rows)
                if remaining <= 0:
                    raise AdmissionError('budget', '已达到当日费用预算')
                # 未报价的模型不能绕过费用上限。
                if inp is None or (outputs and out is None):
                    raise AdmissionError('budget', '费用预算已启用，请先设置当前模型单价')
                units = remaining * 1_000_000 - inputs * input_rate
                if units < 0:
                    raise AdmissionError('budget', '剩余费用预算不足')
                if outputs and out:
                    cap = math.floor(units / out)
                    available = cap if available is None else min(available, cap)
            if available is not None:
                if available < (1 if outputs or not inputs else 0) or (fixed_output and available < outputs):
                    raise AdmissionError(reason, '当前密钥今日额度不足' if reason == 'key_limit' else '当日 Token 预算不足')
                outputs = min(outputs, available)
        token = uuid.uuid4().hex
        self.pending[token] = {**entry, 'total_tokens': max(1, inputs + outputs),
                               'cost': (inputs * input_rate + outputs * (out or 0)) / 1_000_000}
        return token, outputs

    @staticmethod
    def _add_rows(db, day, provider, key_id, plugin, model, operation, usages):
        """一个文件写一行累计值，调用数、定价和缓存命中按每条成功请求计算。"""
        requests = inputs = outputs = cached = total = unpriced = hits = unknown = 0
        cost = 0.0
        for usage in usages:
            i, o, c, t = counts(usage)
            amount = price(provider, model, i, o, c)
            requests += 1
            inputs += i
            outputs += o
            cached += c
            total += t
            hits += int(c > 0)
            unpriced += int(amount is None)
            cost += amount or 0
            if not t and not any(usage.get(k) is not None for k in (
                'prompt_tokens', 'input_tokens', 'promptTokenCount', 'completion_tokens', 'output_tokens',
                'candidatesTokenCount', 'total_tokens', 'totalTokenCount',
            )):
                unknown += 1
        if not requests:
            return
        db.execute("""
            INSERT INTO daily(date,provider_id,key_id,plugin,model,operation,requests,input_tokens,output_tokens,
                              cached_tokens,total_tokens,cost,unpriced,cache_hits,unknown_usage)
            VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT DO UPDATE SET
              requests=requests+excluded.requests,input_tokens=input_tokens+excluded.input_tokens,
              output_tokens=output_tokens+excluded.output_tokens,cached_tokens=cached_tokens+excluded.cached_tokens,
              total_tokens=total_tokens+excluded.total_tokens,cost=cost+excluded.cost,
              unpriced=unpriced+excluded.unpriced,cache_hits=cache_hits+excluded.cache_hits,
              unknown_usage=unknown_usage+excluded.unknown_usage
            """, (day, provider['id'], key_id, plugin, model, operation, requests, inputs, outputs,
                  cached, total, cost, unpriced, hits, unknown))

    def settle_batch(self, provider, key_id, plugin, model, batch_id, files):
        """全部文件下载并校验后，在同一事务内写入收据、累计用量、释放整批预留。"""
        day = date.today().isoformat()
        with closing(self._open()) as db, db:
            for file_id, rows in files.items():
                receipt = f"batch:{provider['id']}:{key_id}:{batch_id}:{file_id}"
                if db.execute('INSERT OR IGNORE INTO receipts VALUES (?)', (receipt,)).rowcount:
                    self._add_rows(db, day, provider, key_id, plugin, model, 'batch',
                                   (row['usage'] for row in rows if not row['error']))
            db.execute('DELETE FROM outstanding WHERE provider_id=? AND key_id=? AND batch_id=?',
                       (provider['id'], key_id, batch_id))

    def record(self, provider, key_id, plugin, model, operation, usage, receipt=''):
        with closing(self._open()) as db, db:
            if receipt and not db.execute('INSERT OR IGNORE INTO receipts VALUES (?)', (receipt,)).rowcount:
                return
            self._add_rows(db, date.today().isoformat(), provider, key_id, plugin, model, operation, [usage or {}])
