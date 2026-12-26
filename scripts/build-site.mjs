// Cloudflare 빌드에서는 공개에 필요한 파일만 복사한다. 원문 표는 DART에서 조회한다.
import {mkdirSync, readFileSync, writeFileSync, copyFileSync, readdirSync} from 'node:fs';
import {fileURLToPath} from 'node:url';

process.chdir(fileURLToPath(new URL('../', import.meta.url)));
mkdirSync('dist/data', {recursive:true});
mkdirSync('dist/fonts', {recursive:true});
const read = key => JSON.parse(readFileSync('site/data/'+key+'.json','utf8'));
const save = (key,value) => writeFileSync('dist/data/'+key+'.json', JSON.stringify(value));
const files = ['index.html','dashboard.css','deal-popup.js','fonts/PretendardVariable.woff2','fonts/LICENSE.txt'];
for (const key of ['ipo','ipo_firstday','issues','lockups','news','prices']) {
  files.push('data/'+key+'.json');
}
for (const file of files) copyFileSync('site/'+file,'dist/'+file);

// A failed job can leave an old status file containing a URL with its API key.
const status = read('status');
const publicStatus = {};
for (const source of ['dart','ipo','krx','lockup','news']) {
  if (!status[source]) continue;
  const {ok,last_attempt,last_success} = status[source];
  const timestamp = v => /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:Z|[+-]\d{2}:\d{2})$/.test(v) ? v : undefined;
  publicStatus[source] = {ok:ok===true, last_attempt:timestamp(last_attempt),
    last_success:timestamp(last_success), message:ok===true?'':'수집 실패'};
}
save('status', publicStatus);

const investors = read('investors');
const names = new Map();
const fields = ['deal_id','institution','type','amount','amount_first','amount_table','amount_paid',
  'share_pct','corp_name','product','first_rcept_dt','status','rcept_no'];
const institutionTypes = new Set(['운용사','펀드','증권사','일반법인','신기사 조합','조합·펀드','금융기관','캐피탈','VC','VC 조합']);
const rows = investors.rows.filter(v=>institutionTypes.has(v.type) && v.institution).map(v=>{
  names.set(JSON.stringify([v.deal_id,v.name]), v.institution);
  const row = Object.fromEntries(fields.map(key=>[key,v[key]]));
  row.name = row.institution;
  row.manager = row.institution==='운용사 미확인'?'미확인':row.institution;
  return row;
});
save('investors',{updated:investors.updated,rows});
const deals = read('deals');
deals.public_view = true;
for (const d of deals.deals) {
  delete d.investors;
  delete d.investors_first;
  if (d.paid_confirmed) delete d.paid_confirmed.note;
  delete d.investor_table_note;
  for (const filing of d.filings || []) {
    if (!filing.investor_changes) continue;
    filing.investor_changes = filing.investor_changes.flatMap(x=>{
      const institution = names.get(JSON.stringify([d.id,x.name]));
      return institution ? [{institution,name:institution,kind:x.kind,before:x.before,after:x.after}] : [];
    });
  }
}
save('deals',deals);

// Free-text investor changes in older summaries predate institutional filtering.
const monthly = read('monthly');
const known = new Set(rows.map(row => row.institution));
for (const byMonth of Object.values(monthly.official.briefs || {})) {
  for (const brief of Object.values(byMonth)) {
    brief.events = brief.events.filter(event => event.kind !== '인수자 교체');
    const top = brief.participants.top;
    brief.participants.top = top.filter(x => known.has(x.manager));
    if (top.length !== brief.participants.top.length)
      brief.sentences = brief.sentences.filter(t=>!t.startsWith('확인된 인수액 기준'));
  }
}
save('monthly',monthly);
const allowed = new Set([...files,'data/monthly.json','data/status.json','data/investors.json','data/deals.json','data','fonts']);
for (const file of readdirSync('dist',{recursive:true})) {
  if (!allowed.has(file)) throw Error('Unexpected public asset: '+file);
}
console.log('Public dashboard:',deals.deals.length,'deals,',rows.length,'institution rows');
