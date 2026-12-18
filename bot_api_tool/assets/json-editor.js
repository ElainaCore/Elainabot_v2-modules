const numberPattern = /^-?(?:0|[1-9]\d*)(?:\.\d+)?(?:[eE][+-]?\d+)?$/;
const types = {string: '字符串', number: '数值', boolean: '布尔', object: '对象', array: '数组', null: 'null'};

class JsonNumber {
  constructor(raw) {
    if (!numberPattern.test(raw)) throw new Error('请输入有效的 JSON 数值。');
    this.raw = raw;
  }
}

export function readJson(raw) {
  return JSON.parse(raw, (_key, value, context) => {
    if (typeof value !== 'number') return value;
    if (!context && (!Number.isFinite(value) || (Number.isInteger(value) && !Number.isSafeInteger(value)))) {
      throw new Error('当前浏览器需在 JSON 模式编辑这个大数值。');
    }
    return new JsonNumber(context?.source ?? String(value));
  });
}

export function formatJson(value, depth = 0) {
  if (depth > 80) throw new Error('JSON 嵌套过深，请使用原始 JSON。');
  if (value instanceof JsonNumber) return value.raw;
  if (value === null || typeof value !== 'object') return JSON.stringify(value);
  const prefix = '  '.repeat(depth + 1);
  const array = Array.isArray(value);
  const entries = array
    ? value.map(item => formatJson(item, depth + 1))
    : Object.entries(value).map(([key, item]) => `${JSON.stringify(key)}: ${formatJson(item, depth + 1)}`);
  const [start, end] = array ? ['[', ']'] : ['{', '}'];
  if (!entries.length) return start + end;
  return `${start}\n${prefix}${entries.join(`,\n${prefix}`)}\n${'  '.repeat(depth)}${end}`;
}

export function element(tag, options = {}, children = []) {
  const node = Object.assign(document.createElement(tag), options);
  node.append(...children);
  return node;
}

export function button(label, options = {}) {
  return element('button', {type: 'button', textContent: label, ...options});
}

function control(tag, label, options = {}) {
  const input = element(tag, options);
  input.setAttribute('aria-label', label);
  return input;
}

function typeOf(value) {
  if (value instanceof JsonNumber) return 'number';
  if (Array.isArray(value)) return 'array';
  return value === null ? 'null' : typeof value;
}

function blankValue(type) {
  return {string: '', number: 0, boolean: false, object: {}, array: [], null: null}[type];
}

function checkTree(value, depth = 0, budget = {remaining: 500}) {
  if (depth > 18 || --budget.remaining < 0) throw new Error('此请求体字段较多或嵌套较深，请使用 JSON 模式。');
  if (value !== null && typeof value === 'object' && !(value instanceof JsonNumber)) {
    for (const child of Object.values(value)) checkTree(child, depth + 1, budget);
  }
}

class TreeNode {
  constructor(value, {kind, key, remove, onChange}) {
    this.onChange = onChange;
    this.root = kind === 'root';
    this.name = kind === 'object'
      ? control('input', '字段名称', {className: 'name', value: key, spellcheck: false})
      : element('span', {className: 'index', textContent: String(key ?? '')});
    this.type = control('select', '字段类型');
    for (const [name, label] of Object.entries(types)) this.type.add(new Option(label, name));
    this.slot = element('div');
    this.childrenSlot = element('div', {className: 'children'});
    this.childrenList = element('div');
    this.add = button('＋ 添加字段', {className: 'add-node'});
    this.childrenSlot.append(this.childrenList, this.add);
    const row = element('div', {className: `node-row${this.root ? ' root-row' : ''}`});
    if (!this.root) row.append(this.name);
    row.append(this.type, this.slot);
    if (!this.root) {
      const removeButton = button('×', {className: 'remove', title: '移除 JSON 字段'});
      removeButton.setAttribute('aria-label', '移除 JSON 字段');
      removeButton.addEventListener('click', remove);
      row.append(removeButton);
    }
    this.element = element('div', {className: 'tree-node'}, [row, this.childrenSlot]);
    this.add.addEventListener('click', () => this.addChild());
    this.type.addEventListener('change', () => {
      this.setValue(blankValue(this.type.value));
      this.onChange();
    });
    this.name.addEventListener('input', () => {
      this.setSecretType();
      this.onChange();
    });
    this.setValue(value);
  }

  setValue(value) {
    const type = typeOf(value);
    this.type.value = type;
    this.slot.replaceChildren();
    this.childrenList.replaceChildren();
    this.children = [];
    this.input = null;
    this.childrenSlot.hidden = type !== 'object' && type !== 'array';
    if (!this.childrenSlot.hidden) {
      this.add.textContent = type === 'object' ? '＋ 添加字段' : '＋ 添加元素';
      for (const [key, child] of Object.entries(value)) this.insert(child, key);
    } else if (type === 'boolean') {
      this.input = control('select', '布尔值');
      this.input.add(new Option('true', 'true'));
      this.input.add(new Option('false', 'false'));
      this.input.value = String(value);
    } else if (type === 'number') {
      this.input = control('input', '数值', {className: 'mono', value: value.raw ?? String(value), spellcheck: false});
    } else if (type === 'string') {
      this.input = this.stringInput(value);
    }
    if (this.input) this.slot.append(this.input);
  }

  stringInput(value) {
    const input = this.name.value === 'clientSecret'
      ? control('input', '字段值', {type: 'password', value, autocomplete: 'off'})
      : control('textarea', '字段值', {rows: 1, value, spellcheck: false});
    return input;
  }

  setSecretType() {
    if (this.type.value === 'string' && (this.name.value === 'clientSecret') !== (this.input.type === 'password')) {
      const next = this.stringInput(this.input.value);
      this.input.replaceWith(next);
      this.input = next;
    }
  }

  insert(value, key) {
    const child = new TreeNode(value, {
      kind: this.type.value, key, onChange: this.onChange,
      remove: () => {
        this.children.splice(this.children.indexOf(child), 1);
        child.element.remove();
        if (this.type.value === 'array') this.children.forEach((item, index) => { item.name.textContent = index; });
        this.onChange();
      },
    });
    this.children.push(child);
    this.childrenList.append(child.element);
    return child;
  }

  addChild(key, value = '') {
    const array = this.type.value === 'array';
    if (!array && this.type.value !== 'object') return;
    let name = key ?? this.children.length;
    if (!array && key === undefined) {
      name = 'field';
      let serial = 2;
      while (this.children.some(item => item.name.value === name)) name = `field${serial++}`;
    }
    const child = this.insert(value, name);
    (array ? child.type : child.name).focus();
    if (!array) child.name.select();
    this.onChange();
  }

  read() {
    switch (this.type.value) {
      case 'object': {
        const result = Object.create(null);
        for (const child of this.children) {
          const name = child.name.value;
          if (Object.hasOwn(result, name)) throw new Error(`请求体字段「${name}」重复。`);
          result[name] = child.read();
        }
        return result;
      }
      case 'array': return this.children.map(child => child.read());
      case 'null': return null;
      case 'number': return new JsonNumber(this.input.value.trim());
      case 'boolean': return this.input.value === 'true';
      default: return this.input.value;
    }
  }
}

export class JsonTree {
  constructor(container, onChange) {
    this.container = container;
    this.onChange = onChange;
  }

  load(value) {
    checkTree(value);
    this.root = new TreeNode(value, {kind: 'root', onChange: this.onChange});
    this.container.replaceChildren(this.root.element);
  }

  read() { return this.root.read(); }
  get isObject() { return this.root?.type.value === 'object'; }
  get fields() { return this.isObject ? this.root.children.map(child => child.name.value) : []; }

  addField(name, value) { this.root.addChild(name, value); }
}
