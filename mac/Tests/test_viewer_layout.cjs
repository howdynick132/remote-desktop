const {test}=require('node:test');
const assert=require('node:assert/strict');
const fs=require('node:fs');
const path=require('node:path');
const source=fs.readFileSync(path.join(__dirname,'../web/assets/viewer-layout.js'),'utf8');
const modulePromise=import('data:text/javascript;base64,'+Buffer.from(source).toString('base64'));
const rect={x:10,y:20,width:1366,height:768};
test('real matching display maps viewer edges and center without stretching',async()=>{
  const {normalizedPoint:p}=await modulePromise;
  assert.deepEqual(p(rect,1366,768,10,20),{x:0,y:0});
  assert.deepEqual(p(rect,1366,768,1376,788),{x:1,y:1});
  assert.deepEqual(p(rect,1366,768,693,404),{x:.5,y:.5});
});
test('Chromebook fullscreen and windowed dimensions match real viewer area',async()=>{
  const {viewerSize}=await modulePromise;
  assert.deepEqual(viewerSize(1366,768),{width:1536,height:864});
  assert.deepEqual(viewerSize(1366,704),{width:1536,height:792});
  assert.deepEqual(viewerSize(3840,2160),{width:1920,height:1080});
  assert.deepEqual(viewerSize(390,669),{width:438,height:752});
});
test('fit retains its original letterbox-aware mapping',async()=>{
  const {normalizedPoint:p}=await modulePromise;
  const width=1710*(768/1112),left=10+(1366-width)/2;
  assert.equal(p(rect,1710,1112,left,404).x,0);
  assert(Math.abs(p(rect,1710,1112,left+width,404).x-1)<1e-10);
});
test('portrait and empty viewport inputs remain bounded',async()=>{
  const {normalizedPoint:p}=await modulePromise;
  assert.deepEqual(p({x:0,y:0,width:390,height:700},1710,1112,195,350),{x:.5,y:.5});
  assert.deepEqual(p(rect,1710,1112,-200,1000),{x:0,y:1});
  assert.deepEqual(p({x:0,y:0,width:0,height:0},1710,1112,0,0),{x:.5,y:.5});
});
