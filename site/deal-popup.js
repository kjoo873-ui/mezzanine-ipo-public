// 원문 인수자명은 사용하지 않는다. 화면에서 이미 같은 기관별로 합친 배정 내역을 받는다.
function setupDealPopup({byId, invBy, esc, won, serNo, decDt, dart, unknownManager}) {
  const modal = document.getElementById('dealPopup');
  const content = modal.querySelector('.pop-body');
  const money = value => value == null ? '미확인' : value < 1e6 ? won(value)+'원' :
    (value/1e8).toLocaleString('ko-KR',{maximumFractionDigits:2})+'억';
  const rate = value => value == null ? '–' : value+'%';
  const date = value => value ? value.slice(2).replaceAll('-','.') : '–';
  const categories = {
    '운용사':['운용사','#326cf6'], '증권사':['증권사','#8055df'],
    '조합·펀드':['조합','#5849c8'], '신기사 조합':['조합','#5849c8'], 'VC 조합':['조합','#5849c8'],
    'VC':['VC','#e37f22'], '일반법인':['일반법인','#df518f'],
    '금융기관':['금융기관','#129891'], '캐피탈':['캐피탈','#b3792f']
  };
  function allocations(d) {
    const rows = invBy[d.id] || [];
    if (!rows.length) return '<p class="pop-empty">공시에서 확인된 기관별 배정 내역이 없습니다.</p>';
    const groups = new Map();
    for (const row of rows) {
      const [title,color] = row.name===unknownManager ? [unknownManager,'#8896ad'] :
        categories[row.type] || ['기타','#75863b'];
      if (!groups.has(title)) groups.set(title,{title,color,items:[],sum:0});
      const g = groups.get(title);
      g.items.push(row);
      g.sum += row.amount || 0;
    }
    const all = [...groups.values()].sort((a,b)=>b.sum-a.sum);
    const total = all.reduce((s,g)=>s+g.sum,0);
    const base = d.amount || total;
    const valid = base>0 && total>0 && total<=base;
    const share = value => valid && value!=null ? (value*100/base).toFixed(1)+'%' : '';
    const segments = [...all];
    if (valid && base>total) segments.push({title:'나머지',color:'#b6bfce',sum:base-total});
    const bar = valid ? `<div class="pop-bar" aria-hidden="true">${segments.map(g=>
      `<span style="background:${g.color};width:${100*g.sum/base}%">${g.sum/base>=0.24?share(g.sum):''}</span>`).join('')}</div>
      <div class="pop-key">${segments.map(g=>`<span style="--tone:${g.color}">${g.title} ${share(g.sum)}</span>`).join('')}</div>` : '';
    const note = !valid ? '배정액 대조 필요 · 비중 미표시' : !d.amount ? '확인 배정액 기준' :
      total<base ? '발행액 기준 · 나머지는 기관별 금액 미집계분' : '발행액 기준';
    return `<section class="pop-panel"><h3>인수기관 <small>${note}</small></h3>${bar}
      <div class="pop-groups">${all.map(g=>`<section style="--tone:${g.color}">
        <div class="pop-line"><b>${g.title}</b><strong>${g.items.some(x=>x.amount==null)?'–':money(g.sum)}</strong><small>${share(g.sum)}</small></div>
        ${g.items.sort((a,b)=>b.amount-a.amount).map(x=>`<div class="pop-line">
          ${x.name===unknownManager?'<span>운용사 미확인</span>':`<a href="#inv/${encodeURIComponent(x.name)}">${esc(x.name)}</a>`}
          <span>${money(x.amount)}</span><small>${share(x.amount)}</small></div>`).join('')}
      </section>`).join('')}</div></section>`;
  }
  function show(d) {
    const mez = d.group==='메자닌', url = dart(d.last_rcept_no);
    const conditions = [
      ['일정', '결정 '+date(decDt(d)), '납입 '+date(d.pay_date), d.maturity && '만기 '+date(d.maturity)],
      ...(mez ? [
        ['금리','표면 '+rate(d.coupon),'만기 '+rate(d.ytm)],
        ['주식',(d.product==='EB'?'교환가 ':d.product==='BW'?'행사가 ':'전환가 ')+(d.conv_price?won(d.conv_price)+'원':'–'),
          '리픽싱 하한 '+(d.refix_floor?won(d.refix_floor)+'원':'–'),d.parity!=null && '패리티 '+rate(d.parity)],
        ['옵션', '풋 청구 '+date(d.puts?.[0]?.start),'콜 비율 '+rate(d.call_pct)]
      ] : [
        ['발행',d.issue_price?'발행가 '+won(d.issue_price)+'원':'발행가 미확인','할인율 '+rate(d.discount_disclosed)],
        ['청약',date(d.sub_date),d.new_shares && '신주 '+won(d.new_shares)+'주']
      ]),
      ['공시',date(d.last_rcept_dt),d.status,d.revisions && '정정 '+d.revisions+'회']
    ];
    modal.querySelector('#popName').textContent=d.corp_name;
    modal.querySelector('.pop-type').textContent=d.group;
    modal.querySelector('.pop-code').textContent=[d.market,d.stock_code].filter(Boolean).join(' · ');
    content.innerHTML=`<section class="pop-panel terms"><h3>${serNo(d)?esc(serNo(d))+'회 ':''}${esc(d.product)}
      <small>${esc(d.method)}</small><strong>${money(d.amount)}</strong></h3>
      <dl>${conditions.map(([title,...fields])=>`<div><dt>${title}</dt><dd>${fields.filter(Boolean).map(v=>'<span>'+esc(v)+'</span>').join('')}</dd></div>`).join('')}</dl>
      </section>${allocations(d)}`;
    const source = modal.querySelector('.pop-source');
    source.hidden=!url;
    source.href=url || '';
    modal.querySelector('.pop-full').href='#deal/'+encodeURIComponent(d.id);
    if (!modal.open) modal.showModal();
    content.scrollTop=0;
  }
  function close() {
    if (history.state?.popup) history.back();
    else { modal.close(); location.replace('#home'); }
  }
  modal.querySelector('button').onclick=close;
  modal.oncancel=e=>{ e.preventDefault(); close(); };
  modal.onclick=e=>{
    if(e.target===modal) close();
    const link=e.target.closest('a[href^="#"]');
    if(link) {
      e.preventDefault();
      modal.close();
      location.replace(link.hash);
    }
  };
  function open(id) {
    if(!byId[id]) return;
    history.pushState({popup:id},'', '#peek/'+encodeURIComponent(id));
    show(byId[id]);
  }
  document.addEventListener('click',e=>{
    const link=e.target.closest('a[href^="#deal/"]');
    if(!link || modal.contains(link) || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    open(decodeURIComponent(link.hash.slice(6)));
  });
  return {open, sync(id) {
    if (id && byId[id]) { show(byId[id]); return true; }
    if (modal.open) modal.close();
    return false;
  }};
}
