// Authorized live hardware test. No VNC-login handoff and no Cloudflare.
const {chromium}=require('playwright');
const {spawn,spawnSync}=require('node:child_process');
const path=require('node:path'), fs=require('node:fs'), assert=require('node:assert/strict');
const root=path.resolve(__dirname,'..');
const profile=JSON.parse(fs.readFileSync(path.join(root,'config/streaming.json'),'utf8'));
const output=process.env.PREVNC_TEST_OUTPUT;
if(!output)throw Error('PREVNC_TEST_OUTPUT required outside repository');
const helper=path.join(root,'vendor/display-helper/DisplayBridge.exe');
const snapshot=()=>JSON.parse(spawnSync(helper,['snapshot'],{encoding:'utf8'}).stdout);
const signature=s=>JSON.stringify(s.displays.map(d=>[d.id,d.width,d.height,d.x,d.y,d.refreshNumerator/d.refreshDenominator]).sort());
const baseline=snapshot();
if(process.env.PREVNC_TEST_STOP_AGENT==='1'){
  const stopped=spawnSync('powershell',['-NoProfile','-Command','Stop-ScheduledTask -TaskName PreVNC-ConsoleAgent'],{encoding:'utf8'});
  assert.equal(stopped.status,0,stopped.stderr);
}
const pattern=spawn(path.join(root,'vendor/display-helper/TestPattern.exe'),[],{cwd:root});
let patternKeys=0;
pattern.stdout.on('data',data=>{patternKeys+=(data.toString().match(/KEY F8/g)||[]).length;});
const fixture=spawn(path.join(root,'.venv/Scripts/python.exe'),[path.join(__dirname,'gaming_fixture.py')],{cwd:root});
const failure=process.env.PREVNC_TEST_FAILURE || 'normal';
fixture.stderr.on('data',d=>process.stderr.write(d));
(async()=>{
  let browser,page;
  const errors=[], logs=[];
  try{
    const base=await new Promise((resolve,reject)=>{
      const timer=setTimeout(()=>reject(Error('Fixture startup timeout')),15000);
      fixture.stdout.on('data',d=>{const match=d.toString().match(/http:\/\/127\.0\.0\.1:\d+/);if(match){clearTimeout(timer);resolve(match[0]);}});
      fixture.once('exit',c=>reject(Error('Fixture exited '+c)));
    });
    browser=await chromium.launch({headless:true,channel:'chrome',args:['--autoplay-policy=no-user-gesture-required']});
    page=await browser.newPage({viewport:{width:1366,height:768}});
    if(process.env.PREVNC_TEST_RELIABILITY==='1')await page.addInitScript(()=>{
      window.bridgeTestSockets=[];
      const NativeWS=window.WebSocket;
      window.WebSocket=new Proxy(NativeWS,{construct(target,args){
        const ws=new target(...args);window.bridgeTestSockets.push(ws);return ws;
      }});
    });
    if(process.env.PREVNC_TEST_BLOCK_UDP==='1')await page.addInitScript(()=>{
      const RealPC=window.RTCPeerConnection;
      const strip=sdp=>sdp.split('\r\n').filter(line=>!line.startsWith('a=candidate:')).join('\r\n');
      window.RTCPeerConnection=class extends RealPC {
        addIceCandidate(){return Promise.resolve();}
        setRemoteDescription(desc){return super.setRemoteDescription({type:desc.type,sdp:strip(desc.sdp)});}
        get localDescription(){const desc=super.localDescription;return desc?{type:desc.type,sdp:strip(desc.sdp)}:null;}
        addEventListener(type,listener,options){
          if(type==='icecandidate')return super.addEventListener(type,event=>{if(!event.candidate)listener(event);},options);
          return super.addEventListener(type,listener,options);
        }
      };
    });
    page.on('pageerror',e=>errors.push(e.stack || String(e)));
    page.on('console',m=>{if(['error','warning'].includes(m.type()))logs.push(m.text());});
    page.on('response',async r=>{if(r.status()>=400)logs.push(`${r.status()} ${r.url()} ${(await r.text().catch(()=>'' )).slice(0,160)}`);});
    await page.goto(base+'/');
    await page.locator('input[name=password]').fill('fixture8');
    // Normal page, not the old video-only path: verify automatic selection.
    await page.evaluate(async()=>{await fetch('/login',{method:'POST',headers:{'Content-Type':'application/x-www-form-urlencoded'},body:'password=fixture8'});});
    const transport=process.env.PREVNC_TEST_TRANSPORT || 'auto';
    let vncRequests=0;
    page.on('websocket',ws=>{if(ws.url().includes('/websockify'))vncRequests++;});
    await page.goto(base+'/desktop?transport='+transport);
    await page.waitForFunction(()=>window.bridgeDiagnostics?.().frames>90,{},{timeout:90000});
    await page.waitForTimeout(2000);
    const current=snapshot();
    assert.equal(current.displays.length,1);
    const original=baseline.displays.find(d=>d.primary), primary=current.displays[0];
    assert.equal(primary.width,profile.host_width ?? profile.width);assert.equal(primary.height,profile.host_height ?? profile.height);
    assert.equal(primary.refreshNumerator/primary.refreshDenominator,original.refreshNumerator/original.refreshDenominator);
    const diagnostics=await page.evaluate(()=>window.bridgeDiagnostics());
    if(process.env.PREVNC_TEST_BLOCK_UDP==='1')assert(diagnostics.stats.videoPipeline.startsWith('data '),'Did not fall back to encoded WSS');
    console.log(JSON.stringify(diagnostics));
    assert.equal(diagnostics.stats.videoWidth,1920);assert.equal(diagnostics.stats.videoHeight,1080);assert.equal(diagnostics.stats.videoFps,60);
    assert.equal(await page.title(),'Remote Desktop');
    assert.equal(await page.locator('#gaming').count(),0);
    assert((await page.locator('header').innerText()).includes('Fast Desktop'));
    if(process.env.PREVNC_TEST_STOP_AGENT!=='1')assert.equal(vncRequests,0,'Unlocked startup unnecessarily connected to VNC');
    // Focus only the observed test pattern, never an unrelated app/dialog.
    // Pattern client origin: outer window x200,y150, standard frame y~31.
    const target=await page.evaluate(()=>{
      const media=document.querySelector('.gaming-layer video, .gaming-layer canvas');
      const s=media.getBoundingClientRect(),scale=Math.min(s.width/1920,s.height/1080);
      return {x:s.x+(s.width-1920*scale)/2+700*scale,y:s.y+(s.height-1080*scale)/2+600*scale};
    });
    await page.mouse.click(target.x,target.y);
    const beforeKeys=patternKeys;
    await page.keyboard.press('F8');
    for(let i=0;i<30 && patternKeys===beforeKeys;i++)await page.waitForTimeout(100);
    assert(patternKeys>beforeKeys,'Remote keyboard never reached the live test window');
    for(const [name,width,height] of [['desktop',1366,768],['mobile',390,844]]){
      await page.setViewportSize({width,height});
      await page.waitForTimeout(500);
      const fit=await page.evaluate(()=>{
        const layer=document.querySelector('.gaming-layer'), media=layer.querySelector('video,canvas');
        const s=layer.getBoundingClientRect(),m=media.getBoundingClientRect();
        return {screen:[s.width,s.height],media:[m.width,m.height],contain:getComputedStyle(media).objectFit,
          overflow:document.documentElement.scrollHeight>innerHeight, visible:getComputedStyle(layer).visibility};
      });
      assert.equal(fit.contain,'contain');assert.equal(fit.overflow,false);assert.equal(fit.visible,'visible');
      await page.screenshot({path:path.join(output,`gaming-${transport}-${name}.png`)});
    }
    await page.setViewportSize({width:1366,height:768});
    await page.locator('#audio').click();
    await page.locator('#fullscreen').click();
    await page.waitForFunction(()=>!!document.fullscreenElement);
    assert.equal(await page.locator('header').evaluate(element=>getComputedStyle(element).display),'none');
    const fullscreenKeys=patternKeys;
    await page.keyboard.press('F8');
    for(let i=0;i<20 && patternKeys===fullscreenKeys;i++)await page.waitForTimeout(100);
    assert(patternKeys>fullscreenKeys,'Keyboard focus was lost when entering fullscreen');
    await page.screenshot({path:path.join(output,`gaming-${transport}-fullscreen.png`)});
    await page.evaluate(()=>document.exitFullscreen());
    await page.locator('#settings-button').click();
    await page.locator('#stats-toggle').click();
    assert(await page.locator('#settings #stream-stats').isVisible());
    await page.waitForTimeout(1500);
    const frames1=(await page.evaluate(()=>window.bridgeDiagnostics())).frames;
    await page.waitForTimeout(3000);
    const frames2=(await page.evaluate(()=>window.bridgeDiagnostics())).frames;
    assert(frames2-frames1>=90,'Decoded video did not continue at >=30fps');
    if(process.env.PREVNC_TEST_RELIABILITY==='1'){
      const journal=()=>JSON.parse(fs.readFileSync(path.join(root,'logs/runtime/display-journal.json'),'utf8'));
      const lease=journal().id;
      const unchanged=label=>{
        assert.equal(journal().id,lease,label+': display lease was unnecessarily replaced');
        assert.equal(journal().phase,'applied',label+': display layout restored during recovery');
        assert.equal(signature(snapshot()),signature(current),label+': display modes changed');
      };
      const frameCount=()=>page.evaluate(()=>window.bridgeDiagnostics().frames);
      const steady=async(label,ms)=>{
        const before=await frameCount();
        await page.waitForTimeout(ms);
        assert((await frameCount())>before+30,label+': video did not continue presenting');
        unchanged(label);console.log('PASS',label);
      };
      await page.route('**/api/bridge/state',route=>route.abort('failed'));
      await steady('status failures do not tear down video',12000);
      await page.unroute('**/api/bridge/state');
      await page.route('**/api/bridge/state',async route=>{
        await new Promise(resolve=>setTimeout(resolve,6000));
        await route.abort('failed').catch(()=>{});
      });
      await steady('hung status checks do not block heartbeats',10000);
      await page.unroute('**/api/bridge/state');
      await page.route('**/api/bridge/heartbeat',route=>route.abort('failed'));
      await steady('brief heartbeat outage preserves layout',7000);
      await page.unroute('**/api/bridge/heartbeat');
      await page.evaluate(()=>{
        Object.defineProperty(document,'hidden',{configurable:true,get:()=>true});
        document.dispatchEvent(new Event('visibilitychange'));
      });
      await steady('hidden tab does not bounce monitors',12000);
      await page.evaluate(()=>{delete document.hidden;document.dispatchEvent(new Event('visibilitychange'));});
      await page.reload();
      await page.waitForFunction(()=>window.bridgeDiagnostics?.().frames>90,{},{timeout:90000});
      unchanged('unlocked reload');console.log('PASS unlocked reload keeps native lease');
      await page.evaluate(()=>{
        for(const ws of window.bridgeTestSockets)if(ws.url.includes('/api/host/stream'))ws.close();
      });
      await page.waitForFunction(()=>window.bridgeDiagnostics?.().failures>0,{},{timeout:15000});
      await page.waitForFunction(()=>window.bridgeDiagnostics?.().mode==='fast' && window.bridgeDiagnostics().frames>90,{},{timeout:90000});
      unchanged('signaling reconnect');console.log('PASS real signaling disconnect recovers on same layout');
      const duplicate=spawnSync(path.join(root,'.venv/Scripts/python.exe'),['-m','pre_vnc.console_agent'],{cwd:root,encoding:'utf8',timeout:10000});
      assert.equal(duplicate.status,0,duplicate.stderr);
      unchanged('duplicate worker');console.log('PASS duplicate worker cannot restore the active layout');
      for(let i=0;i<12;i++)await steady('sustained stream '+(i+1),5000);
      await page.screenshot({path:path.join(output,`reliable-${transport}-recovered.png`)});
    }
    if(failure==='normal'){
      await browser.close();browser=null;page=null;
    }else if(failure==='browser-disconnect'){
      await browser.close(); browser=null; page=null;
    }else if(failure==='gateway-crash'){
      fixture.kill();
    }else if(failure==='engine-crash'){
      const script=`$target=Get-CimInstance Win32_Process -Filter "Name='sunshine.exe'" | Where-Object {$_.ExecutablePath -eq '${root.replace(/'/g,"''")}\\vendor\\sunshine\\Sunshine\\sunshine.exe'}; if(!$target){throw 'Owned engine not found'}; $target | ForEach-Object {Stop-Process -Id $_.ProcessId -Force}`;
      const killed=spawnSync('powershell',['-NoProfile','-Command',script],{encoding:'utf8'});
      assert.equal(killed.status,0,killed.stderr);
    }else if(failure==='agent-crash'){
      const killed=spawnSync('powershell',['-NoProfile','-Command','Stop-ScheduledTask -TaskName PreVNC-ConsoleAgent'],{encoding:'utf8'});
      assert.equal(killed.status,0,killed.stderr);
    }else throw Error('Unknown failure mode '+failure);
    // Verify restoration BEFORE terminating the other fixture processes.
    let autoRestored=false;
    for(let i=0;i<90;i++){
      if(signature(snapshot())===signature(baseline)){autoRestored=true;break;}
      await new Promise(r=>setTimeout(r,500));
    }
    assert(autoRestored,'Automatic restore failed after '+failure);
    console.log('Errors:',JSON.stringify(errors),'Console:',JSON.stringify(logs.slice(0,12)), 'log count:',logs.length);
    assert.deepEqual(errors,[]);
    fs.writeFileSync(path.join(output,`gaming-${transport}-${failure}-evidence.json`),JSON.stringify({diagnostics,errors,logs,framesOver3Seconds:frames2-frames1,primary,baseline:baseline.displays,automaticRestore:true,failure},null,2));
  }catch(e){
    console.error('Errors:',errors,'Logs:',logs);
    if(page){console.error(await page.locator('#status').textContent().catch(()=>''));console.error(JSON.stringify(await page.evaluate(()=>window.bridgeDiagnostics?.()).catch(()=>({}))));await page.screenshot({path:path.join(output,'gaming-failure.png')}).catch(()=>{});}
    throw e;
  }finally{
    await browser?.close();fixture.kill();
    pattern.kill();
    let restored=false;
    for(let i=0;i<90;i++){if(signature(snapshot())===signature(baseline)){restored=true;break;}await new Promise(r=>setTimeout(r,500));}
    assert(restored,'Monitors were not restored by safety logic');
    console.log('Original monitor topology and refresh restored.');
  }
})().catch(e=>{console.error(e);process.exitCode=1;});
