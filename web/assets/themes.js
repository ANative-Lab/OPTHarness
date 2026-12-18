/* Theme preferences are local UI state; no experiment settings or API writes. */
'use strict';
(() => {
  const key='optharness.theme.v1';
  const choices={
    ocean:{label:'深海蓝',background:'#101c2b',scheme:'dark'},
    graphite:{label:'石墨紫',background:'#211f2b',scheme:'dark'},
    forest:{label:'松针绿',background:'#172b25',scheme:'dark'},
    light:{label:'经典浅色',background:'#f4f7fa',scheme:'light'},
  };
  const valid=value=>Object.prototype.hasOwnProperty.call(choices,value);
  let selected='ocean';
  try{const saved=localStorage.getItem(key);if(valid(saved))selected=saved}catch{/* Storage restrictions still allow in-page switching. */}
  function paint(value){
    selected=valid(value)?value:'ocean';
    document.documentElement.dataset.theme=selected;
    document.documentElement.style.colorScheme=choices[selected].scheme;
    document.querySelector('meta[name="theme-color"]')?.setAttribute('content',choices[selected].background);
  }
  paint(selected); // Runs before styles and body paint to avoid a white flash.
  document.addEventListener('DOMContentLoaded',()=>{
    const control=document.getElementById('themeControl');
    const trigger=document.getElementById('themeToggle');
    const menu=document.getElementById('themeMenu');
    const options=[...menu.querySelectorAll('[data-theme-option]')];
    const status=document.getElementById('themeNotice');
    function update(){
      document.getElementById('themeLabel').textContent=choices[selected].label;
      trigger.setAttribute('aria-label',`切换主题，当前为${choices[selected].label}`);
      trigger.title=`切换主题：${choices[selected].label}`;
      for(const option of options){
        const checked=option.dataset.themeOption===selected;
        option.setAttribute('aria-checked',String(checked));
        option.tabIndex=checked?0:-1;
      }
    }
    function close(restoreFocus=false){menu.hidden=true;trigger.setAttribute('aria-expanded','false');if(restoreFocus)trigger.focus()}
    function open(position){
      menu.hidden=false;trigger.setAttribute('aria-expanded','true');
      const current=options.find(o=>o.dataset.themeOption===selected);
      (position==='last'?options.at(-1):position==='first'?options[0]:current).focus();
    }
    function select(value){
      paint(value);update();
      let persisted=true;try{localStorage.setItem(key,selected)}catch{persisted=false}
      status.textContent=`已切换为${choices[selected].label}${persisted?'，下次打开时保留此选择':'；当前浏览器无法保存偏好'}`;
      close(true);
    }
    trigger.addEventListener('click',()=>menu.hidden?open():close(true));
    trigger.addEventListener('keydown',event=>{
      if(event.key==='ArrowDown'||event.key==='ArrowUp'){event.preventDefault();open(event.key==='ArrowUp'?'last':'first')}
    });
    menu.addEventListener('click',event=>{const option=event.target.closest('[data-theme-option]');if(option)select(option.dataset.themeOption)});
    menu.addEventListener('keydown',event=>{
      const current=options.indexOf(document.activeElement);
      let next;
      if(event.key==='ArrowDown')next=(current+1)%options.length;
      if(event.key==='ArrowUp')next=(current-1+options.length)%options.length;
      if(event.key==='Home')next=0;
      if(event.key==='End')next=options.length-1;
      if(next!==undefined){event.preventDefault();options[next].focus()}
      if(event.key==='Escape'){event.preventDefault();close(true)}
      if(event.key==='Tab')close(false);
    });
    document.addEventListener('pointerdown',event=>{if(!control.contains(event.target))close()});
    document.addEventListener('focusin',event=>{if(!control.contains(event.target))close()});
    window.addEventListener('storage',event=>{if(event.key===key){paint(valid(event.newValue)?event.newValue:'ocean');update();close()}});
    update();
  });
})();
