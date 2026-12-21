// Small interface glyphs and the three map illustrations.
const strokes = {
  map:'M9 3h6v5H9zM3 16h6v5H3zM15 16h6v5h-6zM12 8v4m-6 4v-4h12v4',
  list:'M8 5H5a2 2 0 0 0-2 2v13h17V7a2 2 0 0 0-2-2h-3M8 3h7v4H8zM7 12h9m-9 4h6',
  log:'M4 10a9 9 0 1 1 1 7M4 4v6h6m2-3v6l4 2',
  reset:'M4 10a8.5 8.5 0 1 1 1 7M4 4v6h6',
  play:'M6 4.8Q6 3 7.6 4l12 7q1.6 1 0 2l-12 7Q6 21 6 19.2z',
  flask:'M9 3h6m-5 0v7l-6 9a1.3 1.3 0 0 0 1 2h14a1.3 1.3 0 0 0 1-2l-6-9V3M8 14h8',
  clock:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 7v5l3 2',
  plus:'M5 12h14m-7-7v14', close:'M6 6l12 12m0-12L6 18',
  arrow:'M4 12h16m-6-6 6 6-6 6', next:'M10 6l6 6-6 6',
  expand:'M4 9V4h5m6 0h5v5M4 15v5h5m6 0h5v-5',
  shrink:'M9 4v5H4m16 0h-5V4M9 20v-5H4m16 0h-5v5',
  check:'m5 12 5 5 9-10', stop:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M6 6l12 12',
  info:'M21 12a9 9 0 1 1-18 0 9 9 0 1 1 18 0M12 11v5m0-9v.4',
  bucket:'M3 6a9 3 0 1 0 18 0 9 3 0 1 0-18 0M3 6l2 12q7 5 14 0l2-12',
  code:'m7 7-5 5 5 5M17 7l5 5-5 5M14 4l-4 16',
  user:'M16 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0M4 21v-2a8 5 0 0 1 16 0v2',
  hash:'M10 4 6 20m12-16-4 16M4 9h17M3 15h17',
  shield:'M12 2 3 6v6q1 7 9 10 8-3 9-10V6zM8 12l3 3 5-6',
  send:'M3 11 21 3l-8 18-2-8zM11 13 21 3',
}
function icon(id, size=17) {
  return `<svg width="${size}" height="${size}" viewBox="0 0 24 24" fill="${id==='play'?'currentColor':'none'}" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="${strokes[id]}"/></svg>`
}

function bot(agent, size=36) {
  const [edge, base, light] = agent==='A' ? ['#4931b6','#8c79ff','#d5ccff'] : ['#076a83','#27bbcc','#acf4fa']
  return `<svg aria-hidden="true" width="${size}" height="${size}" viewBox="0 0 56 56">
    <g stroke="${edge}" stroke-width="2.4"><path d="M28 15V8"/><circle cx="28" cy="7" r="3.5" fill="${base}"/></g>
    <rect x="1" y="25" width="54" height="15" rx="5" fill="${edge}"/>
    <rect x="6" y="13" width="44" height="36" rx="13" fill="${edge}"/>
    <rect x="6" y="12" width="44" height="34" rx="13" fill="${light}"/>
    <rect x="6" y="15" width="44" height="31" rx="12" fill="${base}"/>
    <rect x="10" y="20" width="36" height="21" rx="9" fill="#202444"/>
    <path d="M21 28v5m14-5v5" stroke="white" stroke-width="4.3" stroke-linecap="round"/>
    </svg>`
}

function platform(color) {
  return `<ellipse cx="80" cy="122" rx="61" ry="16" fill="#3e447e" opacity=".09" filter="blur(5px)"/>
  <path d="M15 95v10q0 5 7 8l50 24q8 4 16 0l50-24q7-3 7-8V95" fill="url(#${color}Side)" stroke="#adb6d8"/>
  <path d="m22 87 50-24q8-4 16 0l50 24q14 7 0 14l-50 24q-8 4-16 0l-50-24q-14-7 0-14Z" fill="#fff" stroke="#b8c3e0"/>
  <path d="m27 94 53-25 53 25-53 25Z" fill="url(#${color}Top)" stroke="#e2e5ff" stroke-linejoin="round" stroke-width="3"/>
  <path d="m26 86 46-22q8-4 16 0l46 22" fill="none" stroke="white" stroke-width="2"/>
  <path d="M31 107v3m6 0v3m6 0v3" stroke="#8a95ba" stroke-width="2.5" stroke-linecap="round"/>
  <path d="m116 118 13-6" stroke="${color==='gate'?'#6b51ff':'#159de1'}" stroke-width="3" stroke-linecap="round"/>
  <ellipse cx="80" cy="94" rx="32" ry="10" fill="#202c86" opacity=".18" filter="blur(4px)"/>`
}
function gradient(id, colors, vertical=false) {
  return `<linearGradient id="${id}" ${vertical?'x2="0" y2="1"':''}>${colors.map((c,i)=>`<stop offset="${i/(colors.length-1)}" stop-color="${c}"/>`).join('')}</linearGradient>`
}

function device(type) {
  const gate=type==='gate'
  return `<svg viewBox="0 0 160 148" aria-hidden="true"><defs>
  ${gradient(type+'Side',['#ccd4f2','#f5f6ff','#d9ddf3','#bcc6e7','#e7eaff'])}
  ${gradient(type+'Top',gate?['#eeecff','#cec6ff','#f2f1ff']:['#edf8ff','#c8e6ff','#f2fbff'])}
  ${gate?gradient('shield',['#a89bff','#6845fa','#4221ce'],true)+gradient('rim',['#e0dfff','#8e7aff','#4929da']):gradient('metal',['#3583d4','#a6e6ff','#72c9ff','#39a1fc','#256dc7'])+gradient('inside',['#144496','#4baeff'])}
  </defs>${platform(type)}
  ${gate?`<path d="m44 28 32-15 10 1 34 15v23q0 31-33 49l-10 2Q44 83 44 52Z" fill="url(#rim)" stroke="#543acb" stroke-width="1.5"/>
    <path d="m42 29 34-16 35 16v23q0 32-34 51Q42 83 42 52Z" fill="url(#shield)" stroke="#d8d3ff" stroke-width="2"/>
    <path d="m49 34 27-13 28 13v18q0 26-27 43Q49 78 49 52Z" fill="none" stroke="#d6ccff" stroke-width="1.4" opacity=".68"/>
    <path d="m62 55 11 11 20-24" fill="none" stroke="#3a21b8" stroke-width="8" stroke-linecap="round" stroke-linejoin="round"/>
    <path d="m61 53 11 11 20-24" fill="none" stroke="white" stroke-width="8" stroke-linecap="round" stroke-linejoin="round"/>`
  :`<path d="M37 34 46 88a34 14 0 0 0 68 0l9-54Z" fill="url(#metal)" stroke="#2678cd" stroke-width="1.6"/>
    <path d="M38 43a42 16 0 0 0 84 0" fill="none" stroke="#1f70d6" stroke-width="4"/>
    <path d="M35 32v8a45 17 0 0 0 90 0v-8" fill="url(#metal)" stroke="#2372cf" stroke-width="1.4"/>
    <ellipse cx="80" cy="32" rx="45" ry="17" fill="#b9eaff" stroke="#398fe1" stroke-width="1.4"/>
    <ellipse cx="80" cy="32" rx="39" ry="12" fill="url(#inside)"/>
    <path d="M48 39q31-12 64 0-31 10-64 0" fill="#92d9ff" opacity=".6"/>
    <path d="M41 56q39 23 78 0M46 84q34 23 68 0" fill="none" stroke="#fff" stroke-width="1.5" opacity=".6"/>
    <path d="M70 70h8l3 3h10v12H70Z" fill="white"/>`}
  </svg>`
}
