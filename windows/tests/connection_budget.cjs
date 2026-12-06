// Run the actual pinned negotiation wait with fake transport/timers: no host.
const fs=require('node:fs'),path=require('node:path'),assert=require('node:assert/strict');
const root=process.env.PREVNC_TEST_STATIC||path.join(__dirname,'../vendor/moonlight-web/package/static/stream');
const source=fs.readFileSync(path.join(root,'index.js'),'utf8');
const begin=source.indexOf('            const requestedTimeout = this.settings.webrtcConnectTimeoutMs;');
const end=source.indexOf('            this.debugLog(`WebRTC negotiation success:',begin);
assert(begin>0&&end>begin);
const header=source.slice(0,source.indexOf('import '))+source.match(/const WEBRTC_CONNECT_TIMEOUT_MS = \d+;/)[0];
const wait=new Function('window','transport',header+'return __awaiter(this, void 0, void 0, function* () {'+source.slice(begin,end)+'return result;});');
(async()=>{
 for(const [requested,expected] of [[4000,4000],[15000,15000],[undefined,15000],[-1,1500],[999999,15000],[NaN,15000]]){
  let fire,delay,closed=0;
  const timers={setTimeout(fn,ms){fire=fn;delay=ms;return 1;},clearTimeout(){}};
  const transport={close:async()=>{closed++;}};
  const context={settings:{webrtcConnectTimeoutMs:requested},debugLog(){}};
  const failed=wait.call(context,timers,transport);assert.equal(delay,expected);
  await fire();assert.equal(await failed,false);assert.equal(closed,1);
  const connected=wait.call(context,timers,transport);transport.onconnect();assert.equal(await connected,true);
 }
 console.log('PASS actual negotiation wait: auto 4000ms, explicit/default 15000ms, bounded overrides, success cancels fallback');
})().catch(e=>{console.error(e);process.exitCode=1;});
