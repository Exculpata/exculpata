"""Computed contrast and unobstructed native pointer activation."""
from collections import deque
import json
from selenium.common.exceptions import TimeoutException
from browser_navigation import wait_for_replacement

# Composite every ancestor background and opacity, including transparent children.
CONTRAST = """
const el = arguments[0], pseudo = arguments[1], property = arguments[2];
const rgba = s => {
  if (!/^rgba?\\([\\d.,\\s]+\\)$/.test(s)) throw new Error('Unsupported contrast color: ' + s);
  const c=s.match(/[\\d.]+/g).map(Number);
  if(c.length===3)c.push(1);
  if(c.length!==4 || c.slice(0,3).some(v=>v<0 || v>255) || c[3]<0 || c[3]>1)
    throw new Error('Invalid contrast color: ' + s);
  return c;
};
const over = (f,b) => f.slice(0,3).map((v,i) => v*f[3]+b[i]*(1-f[3])).concat(1);
const chain = []; for(let n=el;n;n=n.parentElement) chain.unshift(n);
if(arguments[3]) chain.pop();
// A color-only calculation cannot establish contrast over an image/gradient.
for (const n of chain) {
  const s=getComputedStyle(n);
  if (s.backgroundImage !== 'none' || s.filter !== 'none' || s.mixBlendMode !== 'normal')
    throw new Error('Unsupported contrast paint: image, filter or blending');
}
let bg=[255,255,255,1], fg;
const paint = (i, back) => {
  const s=getComputedStyle(chain[i]);
  const surface=over(rgba(s.backgroundColor),back);
  let pair;
  if(i+1<chain.length) pair=paint(i+1,surface);
  else {
    const style=getComputedStyle(el,pseudo);
    const ink=rgba(style[property]);
    if(pseudo) ink[3]*=Number(style.opacity);
    pair=[over(ink,surface),surface];
  }
  return pair.map(c => over(c.slice(0,3).concat(Number(s.opacity)),back));
};
[fg,bg]=paint(0,bg);
const lum = c => c.slice(0,3).map(v=>{v/=255;return v<=.04045?v/12.92:((v+.055)/1.055)**2.4})
  .reduce((a,v,i)=>a+v*[.2126,.7152,.0722][i],0);
const a=lum(fg),b=lum(bg);
return {ratio:(Math.max(a,b)+.05)/(Math.min(a,b)+.05),fg,bg};
"""

def click_navigation(driver, wait, element, *, whole=False):
    """Settle an unobstructed native pointer target within the existing wait."""
    samples = deque(maxlen=6)
    previous = None

    def stable(current):
        nonlocal previous
        sample = current.execute_script('''const e=arguments[0],r=e.getBoundingClientRect();
            const x=r.left+r.width/2,y=r.top+r.height/2;
            const offscreen=x<0||y<0||x>=innerWidth||y>=innerHeight||
                (arguments[1] && (r.top<0||r.bottom>innerHeight));
            const hit=offscreen ? null : document.elementFromPoint(x,y);
            return {box:[r.left,r.top,r.width,r.height],viewport:[innerWidth,innerHeight],
                offscreen,unobstructed:!!hit&&e.contains(hit),hit_tag:hit?.tagName||null};''', element, whole)
        samples.append(sample)
        if sample['offscreen']:
            previous = None
            current.execute_script("arguments[0].scrollIntoView({block:'center',behavior:'instant'})", element)
            return False
        if not sample['unobstructed']:
            previous = None
            return False
        box = sample['box']
        settled = box == previous
        previous = box
        return settled
    try:
        wait.until(stable)
    except TimeoutException as exc:
        # Geometry only: bounded diagnostics contain no page text or URLs.
        raise TimeoutException('Native pointer positioning did not settle: '
                               + json.dumps(list(samples))) from exc
    element.click()
    wait_for_replacement(driver, wait, element)
