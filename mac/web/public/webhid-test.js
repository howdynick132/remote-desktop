// Standalone read-only probe. No imports from the remote desktop and no network calls.
const $=id=>document.getElementById(id);
const hid=navigator.hid;
const supported=!!hid&&isSecureContext;
let devices=[],selected=null,opened=null,listener=null,timer=null,refresh=null,epoch=0,busy=false;
const result={test:'WebHID touchpad access only; NOT gesture passthrough',
  secureContext:isSecureContext,webHIDAvailable:!!hid,browser:navigator.userAgent,
  picker:null,outcome:'not-started',device:null,reportCount:0,reports:{},error:null};
const hex=value=>'0x'+Number(value).toString(16).padStart(4,'0');
function render(){ $('results').value=JSON.stringify(result,null,2); }
function status(text,detail,kind='idle'){$('status').textContent=text;$('status').dataset.kind=kind;$('detail').textContent=detail;render();}
function inspect(device){
  const touchIds=new Set(),otherIds=new Set(),collections=[];
  function walk(collection,inTouchpad=false){
    const touch=inTouchpad||(collection.usagePage===0x0d&&collection.usage===0x05);
    collections.push({usagePage:hex(collection.usagePage),usage:hex(collection.usage),
      touchpad:touch,inputReportIds:(collection.inputReports||[]).map(report=>report.reportId)});
    for(const report of collection.inputReports||[]) (touch?touchIds:otherIds).add(report.reportId);
    for(const child of collection.children||[])walk(child,touch);
  }
  for(const collection of device.collections||[])walk(collection);
  // Do not observe IDs shared with a non-touchpad collection (e.g. a keyboard).
  const readableIds=[...touchIds].filter(id=>!otherIds.has(id));
  return {name:device.productName||'Unnamed HID interface',vendorId:hex(device.vendorId),productId:hex(device.productId),
    collections,readableTouchpadReportIds:readableIds};
}
function controls(){
  $('choose').disabled=!supported||busy;$('inspect').disabled=!supported||busy;
  $('devices').disabled=!devices.length||busy;
  $('read').disabled=busy||!selected||!inspect(selected).readableTouchpadReportIds.length;
  $('stop').disabled=!busy;
}
function selection(){
  selected=devices[Number($('devices').value)]||null;
  result.device=selected?inspect(selected):null;result.error=null;
  if(!selected){controls();render();return;}
  result.outcome=result.device.readableTouchpadReportIds.length?'touchpad-selected':'no-readable-touchpad-collection';
  status(result.device.readableTouchpadReportIds.length?'Touchpad interface found':'Cannot read this interface',
    result.device.readableTouchpadReportIds.length?'Only its touchpad input-report IDs will be counted. Click Read reports to check access.':
      'No unambiguous Touch Pad input collection is visible. This interface will not be opened; no input will be read.');
  controls();
}
async function choose(all){
  if(!supported||busy)return;
  result.picker=all?'all HID interfaces (inspection only)':'Digitizer / Touch Pad';result.error=null;
  try{
    // Must remain directly inside the user's click; no automatic permission prompt.
    devices=await hid.requestDevice({filters:all?[]:[{usagePage:0x0d,usage:0x05}]});
    $('devices').replaceChildren();
    for(let index=0;index<devices.length;index++){
      const option=document.createElement('option');option.value=String(index);
      option.textContent=devices[index].productName||`HID interface ${index+1}`;$('devices').append(option);
    }
    if(!devices.length){
      selected=null;result.device=null;result.outcome='picker-empty-or-cancelled';
      status('No device selected','An empty or cancelled picker does not prove hardware access is impossible. If nothing was listed, say that when sharing results.');
    }else{$('devices').value='0';selection();}
  }catch(error){result.error={name:error.name,message:error.message};result.outcome='picker-error';status('Device picker failed',`${error.name}: ${error.message}`,'error');}
  controls();render();
}
async function stop(reason='stopped'){
  const wasOpening=result.outcome==='opening';
  epoch++;clearTimeout(timer);clearInterval(refresh);timer=null;refresh=null;
  const device=opened;opened=null;
  if(device&&listener)device.removeEventListener('inputreport',listener);
  listener=null;
  if(device?.opened){try{await device.close();}catch(error){result.closeError=error.name;}}
  busy=false;
  if(wasOpening){
    result.outcome='open-cancelled';result.stoppedBecause=reason;
    status('Open cancelled','No reports were read. If the pending open completes, that connection will be closed immediately.');
  }else if(result.outcome==='reading'){
    result.outcome=result.reportCount?'reports-received':'opened-but-no-reports';
    result.stoppedBecause=reason;
    status(result.reportCount?'Input reports received':'No input reports received',
      result.reportCount?`${result.reportCount} genuine touchpad input reports counted. Bytes and finger contacts were not decoded or stored. Device closed.`:
        'The interface opened, but no allowed touchpad reports arrived. Device closed; this is not evidence of working gesture passthrough.');
  }
  if(result.closeError)status('Could not confirm device closure','Close this test tab to release the interface.','error');
  controls();render();
}
async function read(){
  if(busy||!selected)return;
  const info=inspect(selected),ids=new Set(info.readableTouchpadReportIds);
  if(!ids.size)return;
  const own=++epoch,device=selected;
  result.device=info;result.reportCount=0;result.reports={};result.error=null;
  delete result.closeError;delete result.stoppedBecause;
  result.outcome='opening';busy=true;opened=device;controls();
  status('Opening touchpad…','Requesting access to input reports only. No device commands will be sent.');
  timer=setTimeout(()=>stop('15-second limit'),15000);
  try{
    await device.open();
    if(own!==epoch||document.hidden){if(device.opened)await device.close();return;}
    listener=event=>{
      if(own!==epoch||event.device!==device||!ids.has(event.reportId))return;
      result.reportCount++;
      const report=result.reports[event.reportId] ||= {count:0,minBytes:event.data.byteLength,maxBytes:0};
      report.count++;report.minBytes=Math.min(report.minBytes,event.data.byteLength);
      report.maxBytes=Math.max(report.maxBytes,event.data.byteLength);
      // Deliberately never read/copy the contents of event.data.
    };
    device.addEventListener('inputreport',listener);result.outcome='reading';
    status('Reading for up to 15 seconds','Move one finger, then two, then swipe with three. Only report counts, IDs and lengths are recorded.','reading');
    refresh=setInterval(render,200);
  }catch(error){
    if(own!==epoch)return;
    result.error={name:error.name,message:error.message};result.outcome='open-error';
    await stop('open failed');status('ChromeOS/browser denied access',`${error.name}: ${error.message}`,'error');
  }
}
$('choose').onclick=()=>choose(false);$('inspect').onclick=()=>choose(true);
$('devices').onchange=selection;$('read').onclick=read;$('stop').onclick=()=>stop('Stop button');
$('copy').onclick=async()=>{
  render();
  try{await navigator.clipboard.writeText($('results').value);$('copy').textContent='Copied';}
  catch{$('results').focus();$('results').select();$('copy').textContent='Select and copy results';}
};
document.addEventListener('visibilitychange',()=>{if(document.hidden&&busy)void stop('tab hidden');});
window.addEventListener('pagehide',()=>void stop('page closed'));
hid?.addEventListener('disconnect',event=>{if(event.device===opened)void stop('device disconnected');});
status(supported?'Ready — no device opened':'WebHID unavailable',supported?
  'Click Find touchpad to open Chrome’s device permission picker. Nothing starts automatically.':
  'This needs a secure HTTPS page in a browser that exposes WebHID. No alternative input or simulated gesture will be used.',supported?'idle':'error');
controls();
