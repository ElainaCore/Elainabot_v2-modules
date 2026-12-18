"""Execute an explicitly installed tool in a disposable process, never in the service."""
import asyncio
import contextlib
import inspect
import json
import sys
from collections.abc import Awaitable


async def _await_result(value: Awaitable[object]) -> object:
    return await value


def main() -> None:
    # -I 忽略 PYTHONPATH。仅导入校验库时使用父进程传入的依赖目录，执行工具前恢复。
    packages = sys.argv.pop(1) if len(sys.argv) > 1 else None
    if packages:
        sys.path.insert(0, packages)
    try:
        from jsonschema import Draft202012Validator
    finally:
        if packages:
            sys.path.remove(packages)

    request = json.loads(sys.stdin.buffer.read().decode('utf-8'))
    errors = Draft202012Validator(request['parameters']).iter_errors(request['arguments'])
    error = next(errors, None)
    if error is not None:
        path = '.'.join(str(part) for part in error.absolute_path) or 'arguments'
        print(json.dumps({'ok': False, 'error': f'工具参数不符合 Schema：{path} ({error.validator})'}), flush=True)
        return
    namespace: dict[str, object] = {'__name__': '__agent_tool__'}
    with contextlib.redirect_stdout(sys.stderr):
        exec(compile(request['code'], '<agent-tool>', 'exec'), namespace)
        run = namespace.get('run')
        if not callable(run):
            raise TypeError('工具需要可调用的 run 函数')
        value = run(request['arguments'], request['config'])
        if inspect.isawaitable(value):
            value = asyncio.run(_await_result(value))
    print(json.dumps({'ok': True, 'result': value}, allow_nan=False), flush=True)


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print(json.dumps({'ok': False, 'error': f'{type(error).__name__}: {error}'}), flush=True)
