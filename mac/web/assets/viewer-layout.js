// Preserve proportions. The host renders a real display matching this viewport.
export function viewerSize(width,height) {
  // Midpoint UI size: 12.5% more logical workspace than a 1:1 viewport.
  // Downsampling stays uniform, so text/circles never change proportions.
  width=Math.max(320,width)*1.125;height=Math.max(240,height)*1.125;
  const scale=Math.min(1,1920/width,1200/height);
  return {width:Math.floor(width*scale/2)*2,height:Math.floor(height*scale/2)*2};
}
export function normalizedPoint(rect, sourceWidth, sourceHeight, clientX, clientY) {
  if(rect.width<=0||rect.height<=0||sourceWidth<=0||sourceHeight<=0)return {x:.5,y:.5};
  const scale=Math.min(rect.width/sourceWidth,rect.height/sourceHeight);
  const width=sourceWidth*scale,height=sourceHeight*scale;
  const clamp=value=>Math.max(0,Math.min(1,value));
  return {x:clamp((clientX-rect.x-(rect.width-width)/2)/width),
    y:clamp((clientY-rect.y-(rect.height-height)/2)/height)};
}
