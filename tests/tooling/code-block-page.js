const CodeTest = (() => {
  const mode = new URL(location.href).searchParams.get('mode');
  const requests = [];
  let throwClipboard = false;
  if (mode !== 'missing-prism') globalThis.Prism = {manual:true};
  Object.defineProperty(navigator, 'clipboard', {
    configurable:true, value:mode === 'unsupported' ? undefined : {writeText},
  });

  function writeText(text) {
    if (throwClipboard) throw new Error('clipboard rejected synchronously');
    let resolve, reject;
    const promise = new Promise((yes,no) => {resolve=yes;reject=no;});
    requests.push({text,resolve,reject});
    return promise;
  }

  function check(value, message) {
    if (!value) throw new Error(message);
  }

  function tick() {
    return new Promise(resolve => setTimeout(resolve, 0));
  }

  function fixture(content='  exact &amp; text\n', settings=true) {
    const pre = document.createElement('pre');
    pre.innerHTML = content;
    if (settings) {
      pre.setAttribute('data-prismjs-copy', 'Copiar');
      pre.setAttribute('data-prismjs-copy-success', 'Listo');
      pre.setAttribute('data-prismjs-copy-error', 'Error');
      pre.setAttribute('data-prismjs-copy-timeout', '20');
    }
    document.body.append(pre);
    const controller = CodeBlocks.mount(pre);
    const wrapper = pre.parentElement;
    return {pre,controller,wrapper,code:pre.querySelector('code'),button:wrapper.querySelector('button')};
  }

  async function release(fixture) {
    fixture.controller.dispose();
    fixture.pre.remove();
    fixture.wrapper.remove();
    for (const request of requests.splice(0)) request.resolve();
    throwClipboard = false;
    await tick();
  }

  async function waitState(button, state) {
    while (button.dataset.copyState !== state) await tick();
  }

  function admission() {
    for (const input of [null, undefined, false, 0, '', [], {}, document.createElement('div'), document.createElement('pre')]) {
      check(CodeBlocks.mount(input) === null, 'invalid/detached admission');
    }
    const code = document.createElement('code');
    for (const [classes,expected] of [['language-js','javascript'],['language-xml','markup'],['cmd','batch'],['vb','visual-basic'],['unknown','none'],['','none']]) {
      code.className = classes;
      check(CodeBlocks.language(code) === expected, 'language hint: '+classes);
    }
  }

  async function normalization() {
    const f = fixture('before <code class="js">const x = <b>1</b>;</code> after');
    try {
      check(f.pre.children.length === 1, 'one normalized code element');
      check(f.code.textContent === 'before const x = 1; after', 'exact normalized text');
      check(f.code.classList.contains('language-javascript'), 'language normalization');
      check(f.code.querySelector('b')?.textContent === '1', 'kept authored markup');
      check(f.code.querySelector('.token'), 'real Prism tokenization');
      check(f.button.getAttribute('type') === 'button', 'button type');
      check(f.button.querySelector('span').getAttribute('aria-live') === 'polite', 'announcement contract');
    } finally {await release(f);}
  }

  async function success() {
    const f = fixture();
    try {
      f.button.click();
      f.code.textContent = 'changed before write';
      await tick();
      check(requests.length === 1, 'single clipboard admission');
      check(requests[0].text === '  exact & text\n', 'exact clipboard text');
      check(f.button.disabled, 'pending write disables button');
      f.button.dispatchEvent(new Event('click'));
      check(requests.length === 1, 'disabled synthetic click rejected');
      requests[0].resolve();
      await tick();
      check(f.button.textContent === 'Listo', 'success label');
      check(!f.button.disabled, 'settled write re-enables button');
      await waitState(f.button, 'copy');
      check(f.button.textContent === 'Copiar', 'owned reset timer');
    } finally {await release(f);}
  }

  async function rejection() {
    const f = fixture();
    try {
      f.button.click();await tick();
      requests[0].reject(new Error('clipboard denied'));
      await tick();
      check(f.button.textContent === 'Error', 'rejection label');
      check(!f.button.disabled, 'rejection settles disabled state');
      await waitState(f.button, 'copy');
      throwClipboard = true;
      f.button.click();await tick();
      check(f.button.textContent === 'Error', 'synchronous clipboard rejection');
    } finally {await release(f);}
  }

  async function defaultLabels() {
    const f = fixture('default text', false);
    try {
      check(f.button.textContent === 'Copy', 'default copy label');
      f.button.click();await tick();requests[0].resolve();await tick();
      check(f.button.textContent === 'Copied!', 'default success label');
    } finally {await release(f);}
  }

  async function cutoffBeforeWrite() {
    const f = fixture();
    try {
      f.button.click();
      f.code.textContent = 'changed before disposal';
      f.controller.dispose();await tick();
      check(requests.length === 0, 'disposed controller cannot start native write');
      f.button.dispatchEvent(new Event('click'));await tick();
      check(requests.length === 0, 'aborted listener cannot admit work');
    } finally {await release(f);}
  }

  async function staleSettlement(reject) {
    const f = fixture();
    try {
      f.button.click();await tick();
      const request = requests[0], previous = f.controller, oldButton = f.button;
      f.controller = CodeBlocks.mount(f.pre);
      f.wrapper = f.pre.parentElement;
      f.button = f.wrapper.querySelector('button');
      previous.dispose();
      check(f.pre.parentElement === f.wrapper, 'stale dispose preserves current wrapper');
      if (reject) request.reject(new Error('late denial'));else request.resolve();
      await tick();
      check(oldButton.disabled, 'retired button remains disabled');
      check(f.button.textContent === 'Copiar', 'late settlement preserves replacement label');
      check(!f.button.disabled, 'late settlement preserves replacement admission');
      f.button.click();await tick();
      check(requests.length === 2, 'replacement remains usable');
    } finally {await release(f);}
  }

  async function detachedAdmission() {
    const f = fixture();
    try {
      f.pre.remove();
      f.button.dispatchEvent(new Event('click'));await tick();
      check(requests.length === 0, 'detached code cannot admit clipboard work');
    } finally {await release(f);}
  }

  async function detachedSettlement() {
    for (const outcome of ['resolve', 'reject']) {
      const f = fixture();
      try {
        f.button.click();await tick();
        f.wrapper.remove();
        requests.shift()[outcome](new Error('denied while detached'));await tick();
        check(f.button.dataset.copyState === 'copy', 'detached settlement preserves the label');
        document.body.append(f.wrapper);
        check(!f.button.disabled, 'REVIEW31-029 detached settlement releases the busy state');
        f.button.click();await tick();
        check(requests.length === 1, 'reattached button copies again');
        requests[0].resolve();await tick();
        check(f.button.dataset.copyState === 'copy-success', 'reattached copy updates its label');
        f.wrapper.remove();
        await new Promise(resolve => setTimeout(resolve, 40));
        document.body.append(f.wrapper);
        check(f.button.dataset.copyState === 'copy', 'still-owned detached timer resets label');
      } finally {await release(f);}
    }
  }

  async function movedWrapper() {
    const f = fixture();
    try {
      document.body.append(f.pre);
      f.controller.dispose();
      check(f.wrapper.isConnected, 'foreign wrapper relation preserved');
      check(f.pre.parentElement === document.body, 'moved pre preserved');
    } finally {await release(f);}
  }

  async function changedWrapperClass() {
    const f = fixture();
    try {
      f.wrapper.classList.remove('code-toolbar');
      f.controller.dispose();
      check(f.pre.parentElement === f.wrapper, 'changed wrapper preserved');
    } finally {await release(f);}
  }

  async function staleTimer() {
    const f = fixture();
    try {
      f.button.click();await tick();requests[0].resolve();await tick();
      check(f.button.dataset.copyState === 'copy-success', 'timer admitted');
      f.pre.remove();
      await new Promise(resolve => setTimeout(resolve, 40));
      check(f.button.dataset.copyState === 'copy-success', 'stale timer cannot mutate DOM');
    } finally {await release(f);}
  }

  function detachedWrapper() {
    const host = document.createElement('section');
    host.innerHTML = '<pre>code</pre>';
    document.body.append(host);
    const pre = host.firstElementChild;
    try {
      const first = CodeBlocks.mount(pre), wrapper = pre.parentElement;
      wrapper.remove();
      first.dispose();
      check(!wrapper.classList.contains('code-toolbar'), 'detached toolbar retired');
      host.append(wrapper);
      const next = CodeBlocks.mount(pre);
      check(pre.parentElement.querySelector('button'), 'remount creates a fresh toolbar');
      next.dispose();
    } finally {host.remove();}
  }

  function shadowAdmission() {
    const host = document.createElement('section');
    document.body.append(host);
    try {
      const shadow = host.attachShadow({mode:'open'});
      shadow.innerHTML = '<pre>untouched</pre>';
      const before = shadow.innerHTML;
      check(CodeBlocks.mount(shadow.firstElementChild) === null, 'shadow root parent rejected');
      check(shadow.innerHTML === before, 'shadow markup preserved');
    } finally {host.remove();}
  }

  function retryDisposal() {
    const host = document.createElement('section');
    host.innerHTML = '<pre>code</pre>';
    document.body.append(host);
    const pre = host.firstElementChild;
    try {
      const first = CodeBlocks.mount(pre), wrapper = pre.parentElement;
      const failure = new Error('injected unwrap failure');
      wrapper.before = () => {delete wrapper.before; throw failure;};
      let caught;
      try {first.dispose();} catch (error) {caught = error;}
      check(caught === failure, 'unwrap failure reported');
      first.dispose();
      check(pre.parentElement === host, 'unwrap retried');
      const next = CodeBlocks.mount(pre);
      check(pre.parentElement.querySelector('button'), 'mount after retry');
      next.dispose();
    } finally {host.remove();}
  }

  function wrapperOwnership() {
    retryDisposal();
    shadowAdmission();
    detachedWrapper();
    const host = document.createElement('section');
    host.innerHTML = '<div class="code-toolbar"><span>keep</span><pre>code</pre></div>';
    document.body.append(host);
    const wrapper = host.firstElementChild, pre = wrapper.lastElementChild, sibling = wrapper.firstElementChild;
    try {
      const first = CodeBlocks.mount(pre), next = CodeBlocks.mount(pre);
      first.dispose();
      next.dispose();
      check(wrapper.parentElement === host && pre.parentElement === wrapper, 'REVIEW29-22: authored wrapper retained');
      check(sibling.parentElement === wrapper, 'authored sibling retained');
      host.append(pre);
      const controller = CodeBlocks.mount(pre), generated = pre.parentElement;
      generated.append(sibling);
      controller.dispose();
      check(pre.parentElement === host && sibling.parentElement === host && pre.nextSibling === sibling,
        'new caller content preserved when retiring a generated wrapper');
    } finally {host.remove();}
  }

  function interruptHighlight(pre, run) {
    const failure = new Error('injected toolbar failure');
    let buttons, caught;
    const hooks = Prism.hooks.all.complete;
    hooks.push(({element}) => {
      if (element.parentElement !== pre) return;
      buttons = pre.parentElement.parentElement.querySelectorAll('button');
      throw failure;
    });
    try {run();}
    catch (error) {caught = error;}
    finally {hooks.pop();}
    check(caught === failure, 'highlighting error propagated');
    for (const button of buttons) {
      check(button.disabled && !button.isConnected, 'interrupted clipboard control retired');
    }
    return buttons.length;
  }

  function failedMount() {
    const host = document.createElement('section');
    host.innerHTML = '<pre>before <code class="js">const a = <b>1</b>;</code> after</pre>';
    document.body.append(host);
    const pre = host.firstElementChild, code = pre.querySelector('code'), bold = code.querySelector('b');
    const before = host.innerHTML;
    try {
      check(interruptHighlight(pre, () => CodeBlocks.mount(pre)) === 1, 'one interrupted mount');
      check(host.innerHTML === before, 'failed mount restored original markup');
      check(code.parentElement === pre && bold.parentElement === code, 'authored nodes preserved');
      const retry = CodeBlocks.mount(pre);
      check(host.querySelectorAll('button').length === 1, 'clean mount retry');
      retry.dispose();
    } finally {host.remove();}
  }

  function failedInitialization() {
    const host = document.createElement('section');
    host.innerHTML = '<pre>first</pre><div>skip</div><pre>second</pre><pre>last</pre>';
    document.body.append(host);
    const [, second, last] = host.querySelectorAll('pre');
    let retry = [];
    try {
      const count = interruptHighlight(second, () => CodeBlocks.init(host, 'pre, div'));
      check(count === 2, 'two admitted controllers before failure');
      check(!host.querySelector('.code-toolbar'), 'failed initialization retired wrappers');
      check(!last.querySelector('code'), 'no later mount after failure');
      retry = CodeBlocks.init(host);
      check(retry.length === 3 && host.querySelectorAll('button').length === 3, 'clean batch retry');
    } finally {
      for (const controller of retry) controller.dispose();
      host.remove();
    }
  }

  function failedRollback() {
    const host = document.createElement('section');
    host.innerHTML = '<pre>first</pre><pre>second</pre><pre>third</pre>';
    document.body.append(host);
    const last = host.lastElementChild, before = last.outerHTML;
    const plugin = Prism.plugins.copyToClipboard, dispose = plugin.dispose;
    const hooks = Prism.hooks.all.complete;
    const failure = new Error('injected highlight error'), retired = [];
    let caught;
    hooks.push(({element}) => {
      if (element.parentElement !== last) return;
      plugin.dispose = code => {
        dispose(code);
        retired.push(code.textContent);
        throw new Error(code.textContent);
      };
      throw failure;
    });
    try {CodeBlocks.init(host);}
    catch (error) {caught = error;}
    finally {
      hooks.pop();
      plugin.dispose = dispose;
      host.remove();
    }
    check(caught.cause.cause === failure, 'highlight cause preserved');
    check(caught.cause.errors[1].message === 'third', 'failed mount cleanup preserved');
    check(caught.errors.slice(1).map(error=>error.message).join() === 'second,first', 'batch errors preserved');
    check(retired.join() === 'third,second,first', 'all cleanup attempted in reverse');
    check(last.outerHTML === before && !host.querySelector('.code-toolbar'), 'rollback completed');
  }

  async function initialization() {
    const host = document.createElement('section');
    host.id = 'code-admission';
    host.innerHTML = '<pre>first</pre><pre><code>second</code></pre><div>skip</div>';
    document.body.append(host);
    const initial = CodeBlocks.init(document);
    const controllers = CodeBlocks.init(document, '#code-admission pre,#code-admission div');
    try {
      check(controllers.length === 2, 'init filters invalid nodes');
      check(host.querySelectorAll('.copy-to-clipboard-button').length === 2, 'init wired toolbar');
    } finally {
      for (const controller of controllers) controller.dispose();
      for (const controller of initial) controller.dispose();
      host.remove();
    }
  }

  function invalidGrammars() {
    const code = document.createElement('code');
    const names = [...Object.getOwnPropertyNames(Object.prototype), 'extend', 'insertBefore', 'DFS'];
    for (const name of names) {
      for (const prefix of ['', 'language-']) {
        code.className = prefix + name;
        check(CodeBlocks.language(code) === 'none', 'REVIEW28-54 reserved hint: '+code.className);
      }
    }
    try {
      for (const value of [null, false, 'text', 1, [], /text/]) {
        Prism.languages['test-invalid'] = value;
        code.className = 'language-test-invalid';
        check(CodeBlocks.language(code) === 'none', 'REVIEW28-54 invalid grammar: '+value);
      }
    } finally {delete Prism.languages['test-invalid'];}
  }

  function checkHintCase() {
    const code = document.createElement("code");
    Prism.languages["custom-grammar"] = {};
    try {
      for (const prefix of ["", "language-"]) {
        for (const [hint, expected] of [["JS","javascript"],["jS","javascript"],["Custom-Grammar","custom-grammar"],["UNKNOWN","none"]]) {
          code.className = prefix + hint;
          check(CodeBlocks.language(code) === expected, "grammar case: " + code.className);
        }
      }
    } finally {delete Prism.languages["custom-grammar"];}
  }

  function grammarAdmission() {
    const host = document.createElement('section');
    host.innerHTML = '<pre><code class="language-constructor">literal</code></pre>'+
      '<pre><code class="extend">literal</code></pre><pre><code class="language-JS">const x = 1;</code></pre>';
    document.body.append(host);
    const controllers = [];
    try {
      controllers.push(...CodeBlocks.init(host));
      check(controllers.length === 3, 'REVIEW28-54 later blocks mounted');
      check(host.querySelectorAll('.copy-to-clipboard-button').length === 3, 'all copy controls mounted');
      check(host.querySelectorAll('code.language-none').length === 2, 'unavailable grammars use plain text');
      check(host.querySelector('code.language-javascript .token.keyword'), 'later block highlighted');
      invalidGrammars();
      checkHintCase();
    } finally {
      for (const controller of controllers) controller.dispose();
      host.remove();
    }
  }

  async function normal() {
    const cases = [admission,grammarAdmission,normalization,success,rejection,defaultLabels,cutoffBeforeWrite,
      detachedAdmission,detachedSettlement,movedWrapper,changedWrapperClass,staleTimer,wrapperOwnership,
      failedMount,failedInitialization,failedRollback,initialization];
    for (const run of cases) {
      await run();
      console.log('[BUILD-013] settled '+run.name);
    }
    await staleSettlement(false);await staleSettlement(true);
    return [...cases.map(run=>run.name), 'stale-success', 'stale-error'];
  }

  async function run() {
    if (mode === 'missing-prism') {
      check(typeof Prism === 'undefined', 'missing Prism guard');return [mode];
    }
    if (mode === 'missing-toolbar') {
      check(!Prism.plugins.copyToClipboard, 'missing toolbar guard');return [mode];
    }
    if (mode === 'toolbar-only') {
      const f = fixture();
      try {
        check(f.wrapper.classList.contains('code-toolbar'), 'independent toolbar');
        f.controller.dispose();
        check(!f.wrapper.isConnected, 'toolbar removed without copy plugin');
        check(interruptHighlight(f.pre, () => CodeBlocks.mount(f.pre)) === 0, 'no clipboard controls');
        f.controller = CodeBlocks.mount(f.pre);
        check(f.pre.parentElement.classList.contains('code-toolbar'), 'retry after failure');
      } finally {await release(f);}
      return [mode];
    }
    if (mode === 'unsupported') {
      const f = fixture();
      try {check(!f.button, 'unsupported clipboard has no copy button');}
      finally {await release(f);}
      return [mode];
    }
    return normal();
  }
  return {run};
})();
