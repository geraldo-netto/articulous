/* Prism owns tokenization, theme markup, toolbar and clipboard writes.
 * This adapter supplies author language hints and an explicit teardown boundary. */
const CodeBlocks = (() => {
  const owners = new WeakMap();
  const aliases = {cmd:'batch', vb:'visual-basic', xml:'markup', js:'javascript'};

  function grammarName(hint) {
    const name = Object.hasOwn(aliases, hint) ? aliases[hint] : hint;
    if (!Object.hasOwn(Prism.languages, name)) return null;
    return Prism.util.type(Prism.languages[name]) === 'Object' ? name : null;
  }

  function language(code) {
    const classes = [...code.classList];
    const labelled = classes.find(name => name.startsWith('language-'));
    if (labelled) return grammarName(labelled.slice(9).toLowerCase()) || 'none';
    for (const name of classes) {
      const grammar = grammarName(name);
      if (grammar) return grammar;
    }
    return 'none';
  }

  function highlight(pre, code) {
    const leading = pre.ownerDocument.createDocumentFragment();
    while (pre.firstChild && pre.firstChild !== code) leading.append(pre.firstChild);
    code.prepend(leading);
    while (code.nextSibling) code.append(code.nextSibling);
    if (!code.parentNode) pre.append(code);
    Prism.util.setLanguage(code, language(code));
    code.classList.add('drop-tokens');
    Prism.highlightElement(code);
  }

  function saveMarkup(pre, code) {
    // KeepMarkup can reparent authored descendants during highlighting.
    const tree = [pre, ...pre.querySelectorAll('*')].map(node => [node, [...node.childNodes]]);
    const attributes = [[pre, 'class'], [pre, 'tabindex'], [code, 'class']]
      .map(([node, name]) => [node, name, node.getAttribute(name)]);
    return function restore() {
      for (const [node, children] of tree) {
        node.replaceChildren();
        for (const child of children) node.append(child);
      }
      for (const [node, name, value] of attributes) {
        if (value === null) node.removeAttribute(name);
        else node.setAttribute(name, value);
      }
    };
  }

  function mount(pre) {
    if (pre?.nodeName !== 'PRE' || !pre.isConnected) return null;
    owners.get(pre)?.dispose();
    const code = pre.querySelector(':scope > code') || pre.ownerDocument.createElement('code');
    const parent = pre.parentElement;
    const restore = saveMarkup(pre, code);
    let completed = false, controller;
    try {
      highlight(pre, code);
      completed = true;
    } finally {
      controller = own(pre, code, parent);
      if (!completed) {
        controller.dispose();
        restore();
      }
    }
    return controller;
  }

  function own(pre, code, parent) {
    const wrapper = pre.parentElement !== parent ? pre.parentElement : null;
    const toolbar = wrapper?.querySelector(':scope > .toolbar');
    const controller = {dispose};
    owners.set(pre, controller);

    function dispose() {
      if (owners.get(pre) !== controller) return;
      owners.delete(pre);
      if (!wrapper) return;
      Prism.plugins.copyToClipboard?.dispose(code);
      unwrap();
    }
    function unwrap() {
      if (pre.parentElement !== wrapper || !wrapper.classList.contains('code-toolbar')) return;
      if (toolbar?.parentElement === wrapper) toolbar.remove();
      if (!wrapper.parentNode) return;
      const content = pre.ownerDocument.createDocumentFragment();
      while (wrapper.firstChild) content.append(wrapper.firstChild);
      wrapper.replaceWith(content);
    }
    return controller;
  }

  function init(doc, selector = 'pre') {
    const controllers = [];
    try {
      for (const pre of doc.querySelectorAll(selector)) {
        const controller = mount(pre);
        if (controller) controllers.push(controller);
      }
      return controllers;
    } catch (error) {
      for (const controller of controllers.reverse()) controller.dispose();
      throw error;
    }
  }
  return {language, mount, init};
})();

