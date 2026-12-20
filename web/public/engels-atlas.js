// The separately deployed dashboard keeps its own build and navigation.
(() => {
  function mount() {
    if (new URLSearchParams(location.search).get('city') !== 'engels') {
      document.querySelectorAll('[data-atlas]').forEach(node=>node.remove());
      return;
    }
    const target = document.querySelector('#engels-section:not([hidden] *)')?.closest('header') ||
      document.querySelector('main h1:not([hidden] *)')?.parentElement;
    if (!target || target.querySelector('[data-atlas]')) return;
    const link = document.createElement('a');
    link.dataset.atlas = 'engels';
    link.className = 'control-button';
    link.href = '/engels-atlas.html';
    link.textContent = 'Архивная карта и поиск домов';
    target.append(link);
  }
  new MutationObserver(mount).observe(document.body,{childList:true,subtree:true});
  mount();
})();
