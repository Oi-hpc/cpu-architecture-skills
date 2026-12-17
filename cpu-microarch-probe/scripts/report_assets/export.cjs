// Optional local printing of the self-contained document. No remote fonts or scripts.
const path=require('node:path');
const {pathToFileURL}=require('node:url');
const {chromium}=require('playwright');
const [root,pdf,png]=process.argv.slice(2);
(async()=>{
  const browser=await chromium.launch({headless:true, executablePath:process.env.CHROMIUM_PATH||undefined});
  try {
    const page=await browser.newPage({viewport:{width:1280,height:910},deviceScaleFactor:2,offline:true});
    await page.emulateMedia({media:'print'});
    await page.goto(pathToFileURL(path.join(root,'report.html')).href);
    const errors=await page.evaluate(async()=>{
      await document.fonts.ready;
      const errors=[];
      for (const s of document.querySelectorAll('section')) {
        if (s.scrollHeight>s.clientHeight+1||s.scrollWidth>s.clientWidth+1||
          s.querySelector('footer').getBoundingClientRect().bottom>s.getBoundingClientRect().bottom-4)
          errors.push(s.id+' overflows print page');
        for (const el of s.querySelectorAll('svg text')) {
          const b=el.getBBox(),a=el.ownerSVGElement.viewBox.baseVal;
          if (b.x< -1||b.x+b.width>a.width+1||b.y< -1||b.y+b.height>a.height+2)
            errors.push(s.id+' clipped label '+el.textContent);
        }
      }
      return errors;
    });
    if(errors.length) throw Error(errors.join('\n'));
    if(pdf==='1') await page.pdf({path:path.join(root,'report.pdf'),printBackground:true,preferCSSPageSize:true});
    if(png==='1') for(const el of await page.locator('figure').all()){
      const key=await el.getAttribute('id');
      await el.screenshot({path:path.join(root,'figures',key+'.png')});
    }
  } finally { await browser.close(); }
})().catch(e=>{console.error(e);process.exitCode=1});
