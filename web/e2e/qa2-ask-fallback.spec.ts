import {expect,test,type Route} from '@playwright/test';
import {apiDelete,base,seedSession} from './helpers';
for(const surface of ['Home','Oracle']) for(const mode of ['late','leave','down','403','503']) test(`${surface} ${mode}`,async({page})=>{
 const key=`qa2-ask-${Date.now()}`;await seedSession(key,{name:'QA Exit Target',test:true});
 let post:Route|undefined;let writes=0,reads=0;let answer=false;let sent=0;
 const question='QA isolated late question';
 try{
  await page.clock.install();
  await page.route('**/edition',async r=>{const d=await (await r.fetch()).json();d.features=[...d.features.filter((f:string)=>f!=='oracle_messages'),'home'];await r.fulfill({json:d});});
  await page.route('**/oracle/chat',async r=>{reads++;await r.fulfill({json:{messages:answer?[{q:question,a:'QA unique saved answer',at:sent+70000}]:[]}});});
  await page.route('**/fleet/ask',async r=>{writes++;post=r;if(mode==='down')await r.abort('connectionrefused');else if(mode==='403'||mode==='503')await r.fulfill({status:Number(mode),json:{error:'QA request refused'}});});
  await page.goto(base());
  if(surface==='Oracle')await page.getByRole('button',{name:'Oracle',exact:true}).click();
  const box=page.getByRole('textbox',{name:surface==='Home'?'Ask DuckTerm':'Message Oracle',exact:true});await expect(box).toBeVisible();
  await box.fill(question);sent=await page.evaluate(()=>Date.now());await box.press('Enter');await expect.poll(()=>writes).toBe(1);
  if(mode==='late'||mode==='leave'){
   await page.clock.fastForward(60000);await post!.abort('failed');await page.clock.fastForward(5100);
   await expect.poll(()=>reads).toBeGreaterThan(1);
   if(mode==='late'){
    answer=true;await page.clock.fastForward(5100);await expect(page.getByText('QA unique saved answer',{exact:true})).toHaveCount(1);await page.clock.fastForward(20000);await expect(page.getByText('QA unique saved answer',{exact:true})).toHaveCount(1);
   }else{
    await page.getByRole('button',{name:surface,exact:true}).click();await expect(box).toBeHidden();const before=reads;await page.clock.fastForward(60000);expect(reads).toBe(before);
   }
  }else{
   await expect(page.getByRole('alert').filter({hasText:mode==='down'?/fetch|failed/i:'QA request refused'})).toBeVisible();
   const before=reads;await page.clock.fastForward(90000);expect(reads).toBe(before);
  }
  expect(writes).toBe(1);
 }finally{await apiDelete(`/sessions/${key}`);}
});
