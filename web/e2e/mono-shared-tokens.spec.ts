import { homeDefaults } from '../src/homeGrid';
import { expect, test } from '@playwright/test';
import { mkdtempSync, readFileSync, rmSync, mkdirSync } from 'node:fs';
import { join } from 'node:path';
import { tmpdir } from 'node:os';
import { apiDelete, apiPost, seedSession, postEvent, expandFolder } from './helpers';
const output='/tmp/duckterm-mono-token-review';
mkdirSync(output,{recursive:true});
for(const theme of ['dark','light']) for(const width of [1440,900]) {
 test(`shared tokens ${theme} ${width}`,async({page})=>{
  test.setTimeout(60000);
  page.on("pageerror",e=>console.error("PREVIEW ERROR",e.message));
  const dir=mkdtempSync(join(tmpdir(),'mono-preview-data-'));
  const group='Orchard'; const id=`mono-preview-${theme}-${width}`;
  const keys=[id,`${id}-qa`,`${id}-api`];
  const rules=JSON.parse(readFileSync(join(process.cwd(),'e2e/fixtures/agents-rules.json'),'utf8'));
  try{
   await seedSession(id,{name:'ui-dev',group,cwd:dir,test:true});
   await seedSession(keys[1],{name:'main-qa',group,cwd:dir,test:true});
   await seedSession(keys[2],{name:'api-refactor',group:'Orchard/Backend',cwd:dir,test:true});
   await postEvent({event_type:'PreToolUse',session_key:id,tool_name:'Edit',tool_input:{file_path:'web/src/theme.css'},test:true});
   await postEvent({event_type:'Notification',session_key:keys[1],message:'Ready for your review',notification_type:'permission_prompt',test:true});
   await apiPost('/agents-md',{dir,rules});
   await page.setViewportSize({width,height:1000});
   await page.addInitScript(theme=>localStorage.setItem('rd-theme',theme),theme);
   // Deterministic saved data; no model call or delivered message.
   await page.route('**/folders/*/chat',route=>route.fulfill({json:{messages:[{q:'What is ready for review?',a:'## Search and navigation\n\n**ui-dev** has completed the agent-name search. Full and partial names work with the existing filters.\n\n- Search and inbox filters are ready for review.\n- **main-qa** is checking the narrow layout.\n- **api-refactor** is working on response caching.\n\nThe saved artifact contains the desktop and narrow screenshots.',at:Date.now()}]}}));
   await page.route('**/layouts/home',route=>route.fulfill({json:{revision:'preview',instances:homeDefaults()}}));
   await page.route('**/home/pulse',route=>route.fulfill({json:{events:[
    {kind:'artifact',title:'Agent search walkthrough',name:'ui-dev',session_key:id,at:Date.now()-1800000},
    {kind:'pr',title:'Restore timeline rows',name:'main-qa',repo:'orchard',at:Date.now()-3600000},
    {kind:'release',title:'v0.4.224',repo:'orchard',detail:'Published and installed',at:Date.now()-86400000}
   ]}}));
   await page.route('**/folders/*/prs*',route=>route.fulfill({json:{repos:[],rows:[42,43,44].map((n,i)=>({repo:'/preview/orchard',repo_name:'orchard',github:'example/orchard',branch:['feat/agent-search','fix/timeline','feat/cache'][i],base:'main',session:{key:id,name:'ui-dev'},author:'ui-dev',status:i===2?'ci_running':'open',label:i===2?'Checks running':'Checks passing',needs_you:i===0,checks:{total:5,passed:i===2?3:5,pending:i===2?2:0,failed:0},size:{files:3,additions:39,deletions:6},pr:{number:n,title:['Search agents by name','Restore timeline rows','Cache session reads'][i],url:'https://example.test/pr/'+n,state:'open'},updated_at:Date.now()-i*900000}))}}));
   await page.route('**/analytics/tokens*',route=>route.fulfill({json:{version:1,timezone:'UTC',days:7,today:'2026-11-27',earliest_day:'2026-11-21',options:{agents:[],folders:[],sessions:[]},rows:Array.from({length:7},(_,i)=>({day:'2026-11-'+(21+i),agent:i%2?'codex':'claude-code',input:45000+i*3000,output:9000+i*1000,cache_read:10000,cache_write:0,model:'claude-sonnet-4-5',session:id,session_name:'ui-dev',folder:'Orchard',folder_name:'Orchard'}))}}));
   await page.route('**/oracle/chat',route=>route.fulfill({json:{messages:[{q:'What needs my attention?',a:'Two changes are ready: **agent search** and **workspace navigation**. The API refactor is still running.\n\nReview the search behavior before releasing.',at:Date.now()}]}}));
   await page.route('**/relay',route=>route.fulfill({json:{notes:[{id:'preview-note',session_key:keys[1],name:'main-qa',folder:group,runtime:'codex',status:'open',created_at:Date.now(),kind:'question',question:'Search and inbox filters pass. Ready to release?',options:['Review first','Continue testing']}],rules:[],open:1}}));
   const shot=async(name:string)=>{
    await page.mouse.move(1,999);
    await page.locator('.rd-sidebar-content').evaluateAll(elements=>elements.forEach(el=>el.scrollTop=0));
    await page.evaluate(()=>document.fonts.ready);
    expect(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth)).toBe(true);
    const result=await page.evaluate(()=>({
      background:getComputedStyle(document.body).backgroundColor,
      font:getComputedStyle(document.body).fontFamily,
      corners:[...document.querySelectorAll('button,input,textarea,select')].filter(el=>el.getBoundingClientRect().width>0).map(el=>getComputedStyle(el).borderTopLeftRadius),
    }));
    expect(result.background).toBe(theme==='dark'?'rgb(16, 16, 16)':'rgb(250, 250, 250)');
    expect(result.font).toContain('Geist');
    expect(result.corners.every(value=>value==='0px')).toBe(true);
    await page.screenshot({path:`${output}/${name}-${theme}-${width}.jpg`,type:'jpeg',quality:78});
   };
   await page.goto('/');
   // The dashboard opens on Home; the sidebar and workspace come first here.
   await page.getByRole('button',{name:'Home',exact:true}).click();
   await expandFolder(page,group);
   await page.locator('.rd-row-name').filter({hasText:'ui-dev'}).click();
   await expect(page.locator('.rd-row.selected')).toContainText('ui-dev');
   const texts=['Add name search below Oracle and combine it with filters.','## Agent search is ready\n\nThe search now matches full and partial agent names.\n\n**Verified:**\n- Case-insensitive names\n- Search plus Unanswered inbox\n- Clearing search keeps the selected filters'];
   await page.route(`**/sessions/${id}/messages`,route=>route.fulfill({json:{messages:texts.map((text,i)=>({id:i,message_key:`preview-${i}`,role:i?'assistant':'user',blocks:[{type:'text',text}]}))}}));
   await page.getByRole('button',{name:'Messages',exact:true}).click();
   await expect(page.getByRole('heading',{name:'Agent search is ready'})).toBeVisible();
   const tabs=page.locator('.rd-view-toggle');
   for(const label of ['Terminal','Messages','Timeline','Inbox','Code explorer','Artifacts','PRs','Flows']) {
    const button=tabs.getByRole('button',{name:label,exact:true});
    await expect(button.locator('svg')).toHaveCount(1);
    await button.hover();
    await expect(page.getByRole('tooltip',{name:label,exact:true})).toBeVisible();
    await button.focus();
    await page.keyboard.press('Escape');
    await expect(page.getByRole('tooltip')).toHaveCount(0);
    await button.blur();
    await button.focus();
    await expect(page.getByRole('tooltip',{name:label,exact:true})).toBeVisible();
   }
   await tabs.getByRole('button',{name:'Messages',exact:true}).click();
   await expect(tabs.getByRole('button',{name:'Messages',exact:true})).toHaveAttribute('aria-pressed','true');
   await expect(page.getByRole('tooltip')).toHaveCount(0);
   // UI surfaces are neutral; state indicators and document content may retain color.
   for(const token of ['--bg','--panel','--raise','--fg']) {
    const value=await page.evaluate(token=>getComputedStyle(document.documentElement).getPropertyValue(token).trim(),token);
    expect(value).toMatch(/^#([a-f0-9]{2})\1\1$/i);
   }
   // A grayscale gradient still reads as a bevel: inspect rendered chrome,
   // not only neutral token values, so the rejected 3D sidebar cannot return.
   const chrome = page.locator('.rd-topbar, .rd-agents, .rd-context-pane, .rd-panel-head, .rd-view-toggle, .rd-row.selected, .rd-session-tab.active');
   const surfaces = await chrome.evaluateAll(elements => elements.map(el => {
    const style = getComputedStyle(el);
    return { image: style.backgroundImage, shadow: style.boxShadow };
   }));
   expect(surfaces.length).toBeGreaterThan(5);
   expect(surfaces.every(style => style.image === 'none' && style.shadow === 'none')).toBe(true);
   // Match Home's compact reading size and preserve width on panel collapse.
   await expect(page.locator('.rd-message-reader .rd-msg-text')).toHaveCSS('font-size','13.5px');
   await expect(page.locator('.rd-view-toggle .rd-session-tab').first()).toHaveCSS('height','32px');
   if(width===1440) {
    expect((await page.locator('.rd-agents').boundingBox())!.width).toBe(264);
    expect((await page.locator('.rd-context-pane').boundingBox())!.width).toBe(320);
    await page.getByRole('button',{name:'Collapse Context panel'}).click();
    expect((await page.locator('.rd-agents').boundingBox())!.width).toBe(264);
    expect((await page.locator('.rd-context-pane').boundingBox())!.width).toBe(36);
    await page.getByRole('button',{name:'Show Context panel'}).click();
   }
   await page.mouse.move(1,999);
   expect((await page.locator('.rd-group-head').first().boundingBox())!.height).toBeLessThan(65);
   await shot('sessions');
   await page.getByRole('button',{name:'Settings',exact:true}).click();
   await expect(page.getByRole('region',{name:'Settings',exact:true})).toBeVisible();
   await shot('settings');
   await page.keyboard.press('Escape');
   await page.getByRole('button',{name:'AGENTS.md',exact:true}).click();
   await expect(page.locator('.ar-rule')).toHaveCount(rules.length);
   await expect(page.locator('.ar-header h1')).toHaveCSS('font-size','15px');
   await expect(page.locator('.ar-tools input')).toHaveCSS('border-top-color',theme==='dark'?'rgb(44, 44, 44)':'rgb(217, 217, 217)');
   await page.getByText('About scope',{exact:true}).click();
   await expect(page.getByText('Global, named-agent, and session scopes are not available yet.')).toBeVisible();
   await page.getByText('About scope',{exact:true}).click();
   const edit=page.locator('.ar-edit').first();
   await edit.hover();
   await expect(edit.locator('.ar-icon-hint')).toBeVisible();
   await edit.click();
   await expect(page.locator('.ar-editor')).toBeVisible();
   await page.getByRole('button',{name:'Cancel',exact:true}).click();
   await shot('rules');
   await page.goto('/');
   await page.getByRole('button',{name:'Home',exact:true}).click();
   await page.locator('.rd-group-name').filter({hasText:group}).first().click();
   await expect(page.getByRole('region',{name:`Workspace ${group}`,exact:true})).toBeVisible();
   await expect(page.locator('.rd-folder-answer')).toContainText('Search and navigation');
   await shot('workspace');
   await page.goto('/');
   await expect(page.locator('.rd-home-layer')).toBeVisible();
   await expect(page.locator('.rd-home-layer')).toContainText('What needs my attention?');
   await expect(page.locator('.rd-home-layer')).toContainText('Agent search walkthrough');
   await expect(page.locator('.rd-home-layer')).toContainText('Search agents by name');
   await shot('home');
   // The PR agent owns v2. Check the shipped PR surface without copying their work.
   await page.route(`**/sessions/${id}/prs`,route=>route.fulfill({json:{rows:[{repo:dir,repo_name:'Orchard',branch:'feat/agent-search',base:'main',session:{key:id,name:'ui-dev'},author:'ui-dev',status:'open',label:'Checks passing',needs_you:true,checks:{total:5,passed:5,pending:0,failed:0},size:{files:3,additions:39,deletions:6},pr:{number:42,title:'Search agents by name',url:'https://example.test/pr/42',state:'open'},updated_at:Date.now()}]}}));
   await page.route('**/edition',async route=>{const data=await(await route.fetch()).json();await route.fulfill({json:{...data,features:data.features.filter((f:string)=>f!=='home')}});});
   await page.goto('/');
   await expandFolder(page,group);
   await page.locator('.rd-row-name').filter({hasText:'ui-dev'}).click();
   await page.getByRole('button',{name:'PRs',exact:true}).click();
   await expect(page.getByRole('region',{name:'Pull requests'})).toContainText('Search agents by name');
   await shot('pr-list');
  }finally{
   for(const key of keys) await apiDelete(`/sessions/${key}`);
   await apiDelete('/folders/Orchard%2FBackend');
   await apiDelete('/folders/Orchard');
   rmSync(dir,{recursive:true,force:true});
  }
 });
}
