'use strict';
// Keep the two time axes independent. Daily charts share the selected date.
window.createTrends = ({esc,number}) => {
  const blue = '#169ee5', teal = '#0db498', violet = '#8b5cf6', orange = '#f39a34', rose = '#fc6999';
  const metrics = {
    msg_total:['消息总量','条',violet], msg_received:['接收消息','条',blue], msg_sent:['发送消息','条',rose],
    msg_group:['群聊消息','条',violet], msg_private:['私聊消息','条',orange],
    active_users:['活跃用户','人',teal], active_groups:['活跃群聊','个',blue],
    ev_group_join:['进群','次',blue], ev_group_leave:['退群','次',rose],
    ev_friend_add:['加好友','次',teal], ev_friend_remove:['删好友','次',orange],
    today_hourly_distribution:['今日','条',violet], yesterday_hourly_distribution:['昨日','条',rose],
    recent:['消息量','条',violet]
  };
  const captions = {messages:'TREND',scenes:'CHATS',active:'ACTIVITY',groups:'GROUPS',
    friends:'FRIENDS',hourly:'HOURLY',recent:'RECENT'};
  const daily = [
    ['messages','消息趋势',['msg_total','msg_received','msg_sent']],
    ['scenes','群聊与私聊',['msg_group','msg_private']],
    ['active','活跃趋势',['active_users','active_groups']],
    ['groups','机器人进退群',['ev_group_join','ev_group_leave']],
    ['friends','好友变动',['ev_friend_add','ev_friend_remove']]
  ];
  const valid = n => Number.isFinite(n) && n>=0;
  const hour = h => String(h).padStart(2,'0')+':00';
  const tick = n => n>=1e8 ? +(n/1e8).toFixed(1)+'亿' : n>=1e4 ? +(n/1e4).toFixed(1)+'万' : String(n);
  const read = (n,unit) => valid(n) ? number(n)+' '+unit : '—';
  const peakAt = values => values.indexOf(Math.max(...values.filter(valid)));

  // Break both stroke and fill at missing observations. A single known day is still a dot.
  function curve(values,x,y,base,color,fill,selected,mini=false) {
    let path = '', start, result = '', dots = '';
    // Monotone cubic tangents keep smoothed counts within each adjacent pair of samples.
    function tangent(i) {
      const a = valid(values[i-1]) ? y(values[i])-y(values[i-1]) : 0;
      const b = valid(values[i+1]) ? y(values[i+1])-y(values[i]) : 0;
      return a*b>0 ? 2*a*b/(a+b) : 0;
    }
    values.forEach((value,i) => {
      if (!valid(value)) return;
      const cx = x(i), cy = y(value);
      if (!path) {
        start = cx;
        path = `M${cx} ${cy}`;
      } else {
        const dx = (cx-x(i-1))/3;
        path += ` C${x(i-1)+dx} ${y(values[i-1])+tangent(i-1)/3} ${cx-dx} ${cy-tangent(i)/3} ${cx} ${cy}`;
      }
      if (!valid(values[i+1])) {
        if (fill) result += `<path d="${path}V${base}H${start}Z" fill="${fill}"/>`;
        result += `<path d="${path}" stroke="${color}" stroke-width="${mini?3:5}" stroke-linecap="round" stroke-linejoin="round" fill="none"/>`;
        path = '';
      }
      const selectedHere = selected===i;
      if (!mini && selectedHere) dots += `<circle cx="${cx}" cy="${cy}" r="18" fill="${color}" opacity=".15"/>`;
      if (selectedHere || !mini || (!valid(values[i-1]) && !valid(values[i+1])))
        dots += `<circle cx="${cx}" cy="${cy}" r="${mini?3:selectedHere?9:5}" fill="${selectedHere?'white':color}" stroke="${color}" stroke-width="${selectedHere?4:0}"/>`;
    });
    return result+dots;
  }
  function sparkline(data,key,days) {
    if (!Array.isArray(data?.[key])) return '';
    const values = data[key].slice(-days);
    if (!values.some(valid)) return '';
    const color = metrics[key][2], max = Math.max(1,...values.filter(valid));
    const x = i => 5 + i*110/Math.max(1,values.length-1), y = n => 45 - n/max*39;
    return `<svg class="sparkline" viewBox="0 0 120 52" aria-hidden="true">
      ${curve(values,x,y,49,color,color+'1c',values.length-1,true)}</svg>`;
  }
  function summary(id,series,labels) {
    const {values,label,unit} = series;
    const peak = peakAt(values);
    if (peak<0) return '';
    if (!values[peak]) return '<div class="trend-summary">所选时段暂无记录</div>';
    const top = `${esc(labels[peak])} · ${read(values[peak],unit)}`;
    if (id==='hourly') return `<div class="peak">${label}高峰　${top}</div>`;
    const known = values.filter(valid);
    const sum = known.reduce((a,b)=>a+b,0);
    const mean = number(+(sum/known.length).toFixed(1));
    const stat = id==='active' ? `日均${label} ${mean} ${unit}` :
      id==='recent' ? `合计 ${read(sum,unit)}` : `${label} ${read(sum,unit)}　日均 ${mean}`;
    const caption = known.length<labels.length ? `已统计 ${known.length} / ${labels.length} ${id==='recent'?'小时':'天'}` : stat;
    return `<div class="trend-summary"><span>${caption}</span><span>峰值 ${top}</span></div>`;
  }
  function plot(stats,id,title,keys,data,labels,mode) {
    if (!data || !labels.length) return '';
    const offset = mode==='daily' ? Math.max(0,data.labels.length-labels.length) : 0;
    const series = keys.map(key => {
      const [label,unit,color] = metrics[key];
      const raw = Array.isArray(data?.[key]) ? data[key] : [];
      const values = labels.map((_,i)=>raw[offset+i]);
      return {key,label,unit,color,values};
    }).filter(s=>s.values.some(valid));
    if (!series.length) return '';
    let visible = series.filter(s=>!stats.hidden?.has(s.key));
    if (!visible.length) {
      // An older server may have lost a previously visible series.
      stats.hidden?.delete(series[0].key);
      visible = [series[0]];
    }
    const point = stats.points?.[mode];
    const selected = point!=null && point<labels.length ? point : id==='hourly' ? peakAt(visible[0].values) : labels.length-1;
    const highest = Math.max(...visible.flatMap(s=>s.values.filter(valid)));
    const order = 10 ** Math.floor(Math.log10(Math.max(highest/3,1)));
    const step = Math.max(1,Math.ceil(highest/(order*3)))*order;
    const gap = 600 / Math.max(1,labels.length-1);
    const x = i => 96 + i*gap, y = n => 264 - n/(3*step)*238;
    const grid = [0,1,2,3].map(i => `<path stroke="#8d7c9d" stroke-opacity=".18" stroke-width="1.5" d="M96 ${y(i*step)}H696"/>
      <text x="77" y="${y(i*step)+8}" text-anchor="end">${tick(i*step)}</text>`).join('');
    // With 12 samples, seven ticks can put two adjacent hour labels against one another.
    const steps = Math.min(labels.length-1,mode==='recent'?5:6);
    const ticks = Array.from({length:steps+1},(_,i)=>{
      const idx = Math.round(i*(labels.length-1)/(steps || 1));
      const text = mode==='daily' ? labels[idx] : labels[idx].slice(-5,-3)+'时';
      return `<text x="${x(idx)}" y="316">${esc(text)}</text>`;
    }).join('');
    const curves = visible.map(({key,color,values},i) =>
      `<g data-curve="${key}">${curve(values,x,y,264,color,i===0?`url(#fill-${id})`:'',selected)}</g>`).join('');
    const hit = labels.map((label,i)=>{
      const tip = visible.map(s=>s.label+' '+read(s.values[i],s.unit)).join('，');
      return `<button data-do="overview-filter" data-plot="${mode}" data-point="${i}" aria-label="${esc(label+'，'+tip)}"
        aria-pressed="${i===selected}" style="left:${x(i)/7.44}%;width:${Math.min(gap,100)/7.44}%"></button>`;
    }).join('');
    const legend = series.map(s => {
      const shown = visible.includes(s);
      return `<button data-do="overview-filter" data-line="${s.key}" style="--line-color:${s.color}"
        aria-pressed="${shown}" ${shown && visible.length===1?'disabled':''}>
        <span>${s.label}</span><b>${read(s.values[selected],s.unit)}</b></button>`;
    }).join('');
    return `<section class="overview-card trends" data-chart="${id}">
      <div class="overview-title"><span data-caption="${captions[id]}">${title}</span><span class="chart-date" aria-live="polite">${esc(labels[selected])}</span></div>
      <div class="trend-legend">${legend}</div>
      <div class="trend-chart"><svg viewBox="0 0 744 336" aria-hidden="true" text-anchor="middle">
        <defs><linearGradient id="fill-${id}" x1="0" y1="0" x2="0" y2="1">
          <stop stop-color="${visible[0].color}" stop-opacity=".24"/><stop offset="1" stop-color="${visible[0].color}" stop-opacity=".02"/>
        </linearGradient></defs>${grid}
        <path d="M${x(selected)} 18V264" stroke="#a19aac" stroke-width="2" stroke-dasharray="6 5"/>
        ${curves}${ticks}</svg>${hit}</div>
      ${summary(id,visible[0],labels)}</section>`;
  }
  function render(stats,days,range) {
    const dates = Array.isArray(stats.chart?.labels) ? stats.chart.labels.slice(-days).map(d=>String(d).slice(-5).replace('-','/')) : [];
    const charts = daily.map(([id,title,keys])=>plot(stats,id,title,keys,stats.chart,dates,'daily')).join('');
    const hourly = stats.hourly;
    const hours = Array.from({length:24},(_,i)=>hour(i));
    const comparison = plot(stats,'hourly','24 小时消息对比',['today_hourly_distribution','yesterday_hourly_distribution'],hourly,hours,'hourly');
    // The framework's dashboard uses the device's hour and includes the current hour.
    const now = new Date().getHours();
    const windowHours = Array.from({length:12},(_,i)=>now-11+i);
    const recent = windowHours.map(h=>h<0 ? hourly?.yesterday_hourly_distribution?.[h+24] : hourly?.today_hourly_distribution?.[h]);
    const times = windowHours.map(h=>(h<0?'昨日 ':'今日 ')+hour((h+24)%24));
    const rolling = plot(stats,'recent','最近 12 小时',['recent'],{recent},times,'recent');
    const jump = (target,label) => `<button class="trend-jump" data-do="trend-jump" data-target="${target}">${label}</button>`;
    const loading = stats.busy && dates.length>0 && dates.length<days;
    return `<div class="daily-plots">
        <div class="trend-range">${range}${comparison?jump('hour-plots','分时 ↓'):''}</div>
        ${loading?`<div class="note">正在加载 ${days} 天趋势，当前显示 ${dates.length} 天</div>`:''}
        ${charts || `<div class="overview-card note">${stats.busy?'正在读取趋势…':stats.chart?.pending?'正在汇总消息…':'暂无趋势数据'}</div>`}
      </div>
      ${comparison?`<div class="hour-plots"><div class="hour-heading">分时统计${jump('daily-plots','日趋势 ↑')}</div>
        ${comparison}${rolling}</div>`:''}`;
  }
  return {render,sparkline};
};
