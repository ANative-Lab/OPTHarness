// Select-only combobox: keep the select value as the shared form state.
// Focus stays on the combobox; keyboard and pointer choices use the same commit.
class ModelPicker {
  constructor(select) {
    this.select = select;
    this.root = select.parentElement;
    this.root.classList.add('model-picker');
    this.button = document.createElement('button');
    this.button.type = 'button';
    this.button.id = select.id + 'Button';
    this.button.className = 'model-picker-trigger';
    this.button.setAttribute('role', 'combobox');
    this.button.setAttribute('aria-haspopup', 'listbox');
    this.button.setAttribute('aria-expanded', 'false');
    this.button.setAttribute('aria-labelledby', select.id + 'Label ' + select.id + 'Value');
    this.list = document.createElement('div');
    this.list.id = select.id + 'List';
    this.list.className = 'model-picker-list';
    this.list.setAttribute('role', 'listbox');
    this.list.setAttribute('aria-labelledby', select.id + 'Label');
    this.list.hidden = true;
    this.button.setAttribute('aria-controls', this.list.id);
    this.root.append(this.button, this.list);
    select.hidden = true;
    select.modelPicker = this;
    this.button.onclick = () => this.list.hidden ? this.open() : this.close();
    this.button.onkeydown = event => this.keydown(event);
    this.button.onblur = () => this.close();
    this.list.onpointerdown = event => event.preventDefault();
    document.addEventListener('pointerdown', event => {
      if (!this.root.contains(event.target)) this.close();
    });
    select.addEventListener('change', () => this.sync());
    this.sync();
  }
  sync() {
    const value = this.select.value;
    this.button.innerHTML = `${modelIcon(value)}<span id="${this.select.id}Value">${esc(value || '选择模型')}</span><span class="model-picker-chevron" aria-hidden="true"></span>`;
    const ids = [...this.select.options].map(option => option.value);
    const signature = JSON.stringify(ids);
    if (signature !== this.signature) {
      this.signature = signature;
      this.list.innerHTML = ids.map((id, index) => `<div id="${this.select.id}Option${index}" role="option" aria-selected="false" class="model-picker-option" data-value="${esc(id)}">${modelIcon(id)}<span>${esc(id)}</span><span class="model-picker-check" aria-hidden="true">✓</span></div>`).join('');
      [...this.list.children].forEach((option, index) => {
        option.onclick = () => { this.active = index; this.commit(); };
        option.onpointermove = () => { this.active = index; this.highlight(false); };
      });
      this.close();
    }
    [...this.list.children].forEach(option => option.setAttribute('aria-selected', String(option.dataset.value === value)));
  }
  open() {
    if (!this.list.children.length) return;
    this.list.hidden = false;
    this.button.setAttribute('aria-expanded', 'true');
    this.active = Math.max(0, this.select.selectedIndex);
    this.highlight();
  }
  close() {
    this.list.hidden = true;
    this.button.setAttribute('aria-expanded', 'false');
    this.button.removeAttribute('aria-activedescendant');
  }
  highlight(scroll = true) {
    [...this.list.children].forEach((option, index) => option.classList.toggle('is-active', index === this.active));
    const option = this.list.children[this.active];
    if (!option) return;
    this.button.setAttribute('aria-activedescendant', option.id);
    if (scroll) option.scrollIntoView({block: 'nearest'});
  }
  commit() {
    const option = this.list.children[this.active];
    if (!option) return;
    this.select.value = option.dataset.value;
    this.select.dispatchEvent(new Event('change', {bubbles: true}));
    this.sync();
    this.close();
  }
  keydown(event) {
    const key = event.key;
    if (key === 'Tab') { this.close(); return; }
    if (key === 'Escape') { event.preventDefault(); this.close(); return; }
    if (['Enter', ' ', 'ArrowDown', 'ArrowUp', 'Home', 'End'].includes(key)) {
      event.preventDefault();
      if (this.list.hidden) { this.open(); if (key !== 'Home' && key !== 'End') return; }
      if (key === 'Enter' || key === ' ') { this.commit(); return; }
      if (key === 'Home') this.active = 0;
      else if (key === 'End') this.active = this.list.children.length - 1;
      else this.active = (this.active + (key === 'ArrowDown' ? 1 : -1) + this.list.children.length) % this.list.children.length;
      this.highlight();
    } else if (key.length === 1 && !event.ctrlKey && !event.metaKey && !event.altKey) {
      event.preventDefault();
      if (this.list.hidden) this.open();
      this.search = Date.now() - (this.searchTime || 0) > 700 ? key : (this.search || '') + key;
      this.searchTime = Date.now();
      const index = [...this.select.options].findIndex(option => option.value.toLowerCase().startsWith(this.search.toLowerCase()));
      if (index >= 0) { this.active = index; this.highlight(); }
    }
  }
}
