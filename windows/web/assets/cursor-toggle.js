// Keep the capture preference when this tab reloads or reconnects.
export function setupCursorSettings({screen,button,onChange=()=>{},refocus=()=>{}}) {
  let mode='none',busy=false;
  const storageKey='windows-remote-hide-host-cursor';
  if(history.state?.hideHostCursor===true)mode='host';
  try{
    const saved=sessionStorage.getItem(storageKey);
    if(saved!==null)mode=saved==='true'?'host':'none';
  }catch{}
  button.textContent='Cursor settings';
  button.removeAttribute('aria-pressed');
  button.setAttribute('aria-haspopup','dialog');
  button.setAttribute('aria-expanded','false');
  const anchor=document.createElement('div');anchor.className='cursor-settings';
  button.before(anchor);anchor.append(button);
  const panel=document.createElement('div');panel.id='cursor-settings-panel';
  panel.className='cursor-panel';panel.hidden=true;panel.setAttribute('role','dialog');
  panel.setAttribute('aria-label','Cursor settings');button.setAttribute('aria-controls',panel.id);
  const options=['local','host'].map(value=>{
    const option=document.createElement('button');option.type='button';option.id=`hide-${value}-cursor`;
    option.className='cursor-option';option.setAttribute('role','checkbox');
    option.textContent=`Hide ${value} cursor`;panel.append(option);
    option.addEventListener('click',()=>void select(mode===value?'none':value));
    return option;
  });
  const note=document.createElement('small');note.textContent='Select one, or click it again for neither.';
  note.setAttribute('role','status');panel.append(note);anchor.append(panel);
  function render(){
    screen.classList.toggle('hide-local-cursor',mode==='local');
    screen.classList.toggle('hide-host-cursor',mode==='host');
    button.dataset.cursorMode=mode;
    options.forEach((option,i)=>{option.setAttribute('aria-checked',String(mode===(i?'host':'local')));option.setAttribute('aria-disabled',String(busy));});
  }
  async function select(next){
    if(busy)return;
    busy=true;render();
    try{
      await onChange(next,mode);mode=next;
      try{sessionStorage.setItem(storageKey,String(mode==='host'));}catch{}
      try{history.replaceState({...history.state,hideHostCursor:mode==='host'},'');}catch{}
      note.textContent='Select one, or click it again for neither.';
    }
    catch(error){note.textContent=error.message || 'Cursor setting could not be applied.';}
    finally{busy=false;render();}
  }
  function close(focus=false){panel.hidden=true;button.setAttribute('aria-expanded','false');if(focus)button.focus();}
  button.addEventListener('click',()=>{
    panel.hidden=!panel.hidden;button.setAttribute('aria-expanded',String(!panel.hidden));
    if(!panel.hidden){
      const box=anchor.getBoundingClientRect(),width=panel.getBoundingClientRect().width;
      panel.style.left=`${Math.max(12,Math.min(box.left,innerWidth-width-12))-box.left}px`;
      options[0].focus();
    }
  });
  window.addEventListener('resize',()=>close());
  document.addEventListener('pointerdown',event=>{if(!anchor.contains(event.target))close();});
  anchor.addEventListener('focusout',event=>{if(!anchor.contains(event.relatedTarget))close();});
  anchor.addEventListener('keydown',event=>{
    if(panel.hidden)return;
    if(event.key==='Escape'){event.preventDefault();event.stopPropagation();close(true);}
    if(event.key==='ArrowDown'||event.key==='ArrowUp'){
      event.preventDefault();options[document.activeElement===options[0]?1:0].focus();
    }
  });
  document.addEventListener('fullscreenchange',()=>{close();refocus();});
  render();
  return {get mode(){return mode;},select};
}
