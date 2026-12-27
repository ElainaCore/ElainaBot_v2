<script setup>
const props = defineProps({
  name: { type: String, required: true },
  size: { type: [Number, String], default: 18 },
  color: { type: String, default: '' },
})

const ICONS = {
  'trend-up': '<path d="m3 17 6-6 4 4 8-9M15 6h6v6"/>',
  'trend-down': '<path d="m3 7 6 6 4-4 8 9M15 18h6v-6"/>',
  send: '<path d="m21 3-7.5 18-3.8-7.7L2 9.5 21 3Z"/><path d="m9.7 13.3 5.8-5.8"/>',
  edit: '<path d="m14.5 5.5 4 4M4 20l4.8-1 11-11a2.8 2.8 0 0 0-4-4l-11 11L4 20Z"/>',
  image: '<rect x="3" y="3" width="18" height="18" rx="4"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="m21 15-5-5L5 21"/>',
  list: '<path d="M9 6h12M9 12h12M9 18h12"/><circle cx="4" cy="6" r="1" fill="currentColor"/><circle cx="4" cy="12" r="1" fill="currentColor"/><circle cx="4" cy="18" r="1" fill="currentColor"/>',
  check: '<path d="m5 12 4.5 4.5L19 7"/>',
  return: '<path d="m9 5-5 5 5 5"/><path d="M4 10h11a5 5 0 0 1 5 5v4"/>',
  recall: '<path d="m9 5-5 5 5 5"/><path d="M4 10h9a7 7 0 0 1 7 7v2"/>',
  mute: '<path d="m11 5-5 4H2v6h4l5 4V5Z"/><path d="m17 9 5 6m0-6-5 6"/>',
  'arrow-down': '<path d="M12 4v16m-6-6 6 6 6-6"/>',
  home: '<path d="M3.5 11.5L12 4l8.5 7.5"/><path d="M6 10v8.5A1.5 1.5 0 007.5 20h9a1.5 1.5 0 001.5-1.5V10"/><path d="M10 20v-4.5a2 2 0 014 0V20"/><path d="M19 3l.5 1.2 1.2.5-1.2.5-.5 1.2-.5-1.2-1.2-.5 1.2-.5z" fill="currentColor" stroke="none"/>',
  'document-text': '<path d="M6.5 3h8L19 7.5V20a1 1 0 01-1 1H6.5a1 1 0 01-1-1V4a1 1 0 011-1z"/><path d="M14.5 3v4.5H19"/><path d="M8.5 12.5h7M8.5 16h5"/><path d="M9.5 7l.4 1 1 .4-1 .4-.4 1-.4-1-1-.4 1-.4z" fill="currentColor" stroke="none"/>',
  chatbubbles: '<path d="M12 3.5c4.7 0 8.5 3.2 8.5 7.2 0 4-3.8 7.2-8.5 7.2-.9 0-1.8-.1-2.6-.4L5 19.5l1-3.2c-1.6-1.3-2.5-3.4-2.5-5.6 0-4 3.8-7.2 8.5-7.2z"/><path d="M9 10l.5 1.1 1.1.5-1.1.5-.5 1.1-.5-1.1-1.1-.5 1.1-.5z" fill="currentColor" stroke="none"/><path d="M14 8l.7 1.5 1.5.7-1.5.7-.7 1.5-.7-1.5-1.5-.7 1.5-.7z" fill="currentColor" stroke="none"/>',
  'extension-puzzle': '<path d="M9.5 4.8a2 2 0 014 0c0 .1 0 .2-.1.3h3.1A1.5 1.5 0 0118 6.6v3.2h.7a2 2 0 010 4.1H18v3.5a1.5 1.5 0 01-1.5 1.5h-3.1V19a2 2 0 00-3.9 0v-.1H6.5A1.5 1.5 0 015 17.4v-3.5h-.7a2 2 0 010-4.1H5V6.6a1.5 1.5 0 011.5-1.5h3.1z"/>',
  'stats-chart': '<path d="M3 19c3-1 4-6 6.5-6s3 4 5.5 4 3.5-9 6-11"/><circle cx="9.5" cy="13" r="1.2" fill="currentColor" stroke="none"/><circle cx="15" cy="17" r="1.2" fill="currentColor" stroke="none"/><path d="M19 3.5l.5 1.2 1.2.5-1.2.5-.5 1.2-.5-1.2-1.2-.5 1.2-.5z" fill="currentColor" stroke="none"/>',
  server: '<rect x="4" y="4" width="16" height="6.5" rx="3.25"/><rect x="4" y="13.5" width="16" height="6.5" rx="3.25"/><circle cx="8" cy="7.2" r="1" fill="currentColor" stroke="none"/><circle cx="8" cy="16.8" r="1" fill="currentColor" stroke="none"/><path d="M16 6l.4 1 1 .4-1 .4-.4 1-.4-1-1-.4 1-.4z" fill="currentColor" stroke="none"/><path d="M16 15.5l.4 1 1 .4-1 .4-.4 1-.4-1-1-.4 1-.4z" fill="currentColor" stroke="none"/>',
  storefront: '<path d="M4 10l1.5-4.5h13L20 10"/><path d="M4 10c1.3 0 1.3 1.5 2.7 1.5S8 10 9.3 10s1.3 1.5 2.7 1.5S13.3 10 14.7 10s1.3 1.5 2.7 1.5S18.7 10 20 10"/><path d="M5.5 12.5V19A1.5 1.5 0 007 20.5h10a1.5 1.5 0 001.5-1.5v-6.5"/><path d="M10 20.5v-3.5a2 2 0 014 0v3.5"/>',
  'cloud-download': '<path d="M7 17.5a4 4 0 01-.7-7.9A5.5 5.5 0 0117 8.1a4.2 4.2 0 01-.2 8.4"/><path d="M12 12v8"/><path d="M9 17l3 3 3-3"/><path d="M19.5 3.5l.5 1.2 1.2.5-1.2.5-.5 1.2-.5-1.2-1.2-.5 1.2-.5z" fill="currentColor" stroke="none"/>',
  settings: '<circle cx="12" cy="12" r="3"/><path d="M12 3a2 2 0 012 2c0 .5.4 1 .9 1.2.5.2 1.2.1 1.5-.3a2 2 0 012.8 2.8c-.4.3-.5 1-.3 1.5.2.5.7.9 1.2.9a2 2 0 010 4c-.5 0-1 .4-1.2.9-.2.5-.1 1.2.3 1.5a2 2 0 01-2.8 2.8c-.3-.4-1-.5-1.5-.3-.5.2-.9.7-.9 1.2a2 2 0 01-4 0c0-.5-.4-1-.9-1.2-.5-.2-1.2-.1-1.5.3a2 2 0 01-2.8-2.8c.4-.3.5-1 .3-1.5-.2-.5-.7-.9-1.2-.9a2 2 0 010-4c.5 0 1-.4 1.2-.9.2-.5.1-1.2-.3-1.5a2 2 0 012.8-2.8c.3.4 1 .5 1.5.3.5-.2.9-.7.9-1.2a2 2 0 012-2z"/>',
  'log-out': '<path d="M13 4H6.5A1.5 1.5 0 005 5.5v13A1.5 1.5 0 006.5 20H13"/><path d="M10 12h10.5"/><path d="M17.5 8.5L21 12l-3.5 3.5"/><path d="M8.5 7l.4 1 1 .4-1 .4-.4 1-.4-1-1-.4 1-.4z" fill="currentColor" stroke="none"/>',
  menu: '<path d="M4 7c2.7-1.4 5.3 1.4 8 0s5.3-1.4 8 0"/><path d="M4 12c2.7-1.4 5.3 1.4 8 0s5.3-1.4 8 0"/><path d="M4 17c2.7-1.4 5.3 1.4 8 0s5.3-1.4 8 0"/>',
  grip: '<circle cx="8" cy="6" r="1" fill="currentColor" stroke="none"/><circle cx="16" cy="6" r="1" fill="currentColor" stroke="none"/><circle cx="8" cy="12" r="1" fill="currentColor" stroke="none"/><circle cx="16" cy="12" r="1" fill="currentColor" stroke="none"/><circle cx="8" cy="18" r="1" fill="currentColor" stroke="none"/><circle cx="16" cy="18" r="1" fill="currentColor" stroke="none"/>',
  'chevron-back': '<path d="M15 6l-6 6 6 6"/>',
  'chevron-forward': '<path d="M9 6l6 6-6 6"/>',
  'color-palette': '<path d="M12 3a9 9 0 100 18c1.2 0 2-.8 2-1.8 0-.6-.3-1-.6-1.4-.3-.4-.6-.8-.6-1.4 0-1 .9-1.9 2-1.9H17a4 4 0 004-4c0-4.2-4-7.5-9-7.5z"/><circle cx="7.5" cy="11" r="1" fill="currentColor" stroke="none"/><circle cx="9.8" cy="7.3" r="1" fill="currentColor" stroke="none"/><circle cx="14.3" cy="6.8" r="1" fill="currentColor" stroke="none"/><path d="M17 10l.4 1 1 .4-1 .4-.4 1-.4-1-1-.4 1-.4z" fill="currentColor" stroke="none"/>',
  'information-circle': '<circle cx="12" cy="12" r="8.5"/><path d="M12 11v5.5"/><path d="M12 6l.5 1.2 1.2.5-1.2.5-.5 1.2-.5-1.2-1.2-.5 1.2-.5z" fill="currentColor" stroke="none"/>',
  link: '<path d="M10 14a4 4 0 005.7 0l3-3A4 4 0 1013 5.3l-1.2 1.2"/><path d="M14 10a4 4 0 00-5.7 0l-3 3A4 4 0 1011 18.7l1.2-1.2"/>',
  cube: '<path d="M12 2.8l7.8 4.3v9.8L12 21.2l-7.8-4.3V7.1z"/><path d="M4.4 7.2L12 11.5l7.6-4.3"/><path d="M12 11.5v9.5"/><path d="M18.7 2.3l.4 1 1 .4-1 .4-.4 1-.4-1-1-.4 1-.4z" fill="currentColor" stroke="none"/>',
  rocket: '<path d="M12 2.5c3 2 4.5 5.5 4.5 9 0 2-.5 3.8-1.5 5.5h-6c-1-1.7-1.5-3.5-1.5-5.5 0-3.5 1.5-7 4.5-9z"/><circle cx="12" cy="9.5" r="1.8"/><path d="M7.5 14.5L4.5 18l3 .5"/><path d="M16.5 14.5l3 3.5-3 .5"/><path d="M12 17v4.5"/>',
  people: '<circle cx="9" cy="8" r="3.2"/><path d="M3.5 19.5c0-3 2.5-5 5.5-5s5.5 2 5.5 5"/><circle cx="16.5" cy="9" r="2.4"/><path d="M16.5 14.5c2.6 0 4.5 1.8 4.5 4.2"/><path d="M19.5 3l.4 1 1 .4-1 .4-.4 1-.4-1-1-.4 1-.4z" fill="currentColor" stroke="none"/>',
  upload: '<path d="M7 17.5a4 4 0 01-.7-7.9A5.5 5.5 0 0117 8.1a4.2 4.2 0 01-.2 8.4"/><path d="M12 20v-8"/><path d="M9 14.5l3-3 3 3"/><path d="M19.5 3.5l.5 1.2 1.2.5-1.2.5-.5 1.2-.5-1.2-1.2-.5 1.2-.5z" fill="currentColor" stroke="none"/>',
  code: '<path d="M8 7l-4.5 5L8 17"/><path d="M16 7l4.5 5L16 17"/><path d="M13.3 4.5l-2.6 15"/>',
  'open-outline': '<path d="M13 5h6v6"/><path d="M19 5l-9 9"/><path d="M17 13v5.5a1.5 1.5 0 01-1.5 1.5h-10A1.5 1.5 0 014 18.5v-10A1.5 1.5 0 015.5 7H11"/>',
  plus: '<circle cx="12" cy="12" r="8.5" stroke-dasharray="1.5 3.5"/><path d="M12 8.5v7M8.5 12h7"/>',
  trash: '<path d="M4.5 6.5h15"/><path d="M8.5 6.5V5A1.5 1.5 0 0110 3.5h4A1.5 1.5 0 0115.5 5v1.5"/><path d="M6.5 6.5l.9 12.1a2 2 0 002 1.9h5.2a2 2 0 002-1.9l.9-12.1"/><path d="M10 10.5v6M14 10.5v6"/>',
  eye: '<path d="M2.5 12S6 5.5 12 5.5 21.5 12 21.5 12 18 18.5 12 18.5 2.5 12 2.5 12z"/><circle cx="12" cy="12" r="3"/><path d="M12 10.8l.35.85.85.35-.85.35-.35.85-.35-.85-.85-.35.85-.35z" fill="currentColor" stroke="none"/>',
  save: '<path d="M5.5 4H16l3.5 3.5V18.5A1.5 1.5 0 0118 20H5.5A1.5 1.5 0 014 18.5V5.5A1.5 1.5 0 015.5 4z"/><path d="M8 4v4.5h7.5V4"/><circle cx="12" cy="14.5" r="2.8"/><path d="M12 13.4l.35.75.75.35-.75.35-.35.75-.35-.75-.75-.35.75-.35z" fill="currentColor" stroke="none"/>',
  x: '<path d="M17.5 6.5l-11 11M6.5 6.5l11 11"/>',
  file: '<path d="M6.5 3h7.5L19 8v12a1 1 0 01-1 1H6.5a1 1 0 01-1-1V4a1 1 0 011-1z"/><path d="M14 3v5h5"/><path d="M9 14h6M9 17.5h4"/>',
  minus: '<path d="M6 12h12"/>',
  shield: '<path d="M12 21.5s7.5-3.7 7.5-9.5V5.5L12 2.7 4.5 5.5V12c0 5.8 7.5 9.5 7.5 9.5z"/><path d="M12 7.5l.8 1.9 1.9.8-1.9.8-.8 1.9-.8-1.9-1.9-.8 1.9-.8z" fill="currentColor" stroke="none"/>',
  group: '<circle cx="9" cy="7.5" r="3"/><circle cx="17" cy="8.5" r="2.2"/><path d="M2.5 19.5c0-3.3 2.9-5.5 6.5-5.5s6.5 2.2 6.5 5.5"/><path d="M17.5 14.2c2.3.3 4 2 4 4.3"/>',
  globe: '<circle cx="12" cy="12" r="8.5"/><path d="M3.5 12h17"/><path d="M12 3.5c2.3 2.3 3.5 5.3 3.5 8.5s-1.2 6.2-3.5 8.5c-2.3-2.3-3.5-5.3-3.5-8.5s1.2-6.2 3.5-8.5z"/>',
  grid: '<rect x="3.5" y="3.5" width="7" height="7" rx="2.5"/><rect x="13.5" y="3.5" width="7" height="7" rx="2.5"/><rect x="3.5" y="13.5" width="7" height="7" rx="2.5"/><rect x="13.5" y="13.5" width="7" height="7" rx="2.5"/>',
  time: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/><circle cx="7.8" cy="8.8" r=".8" fill="currentColor" stroke="none"/>',
  refresh: '<path d="M20.5 5v5h-5"/><path d="M3.5 12a8.5 8.5 0 0114.5-6l2.5 4"/><path d="M3.5 19v-5h5"/><path d="M20.5 12A8.5 8.5 0 016 18l-2.5-4"/>',
  'alert-circle': '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V13"/><path d="M12 15l.4 1 1 .4-1 .4-.4 1-.4-1-1-.4 1-.4z" fill="currentColor" stroke="none"/>',
  copy: '<rect x="9" y="9" width="11.5" height="11.5" rx="2.5"/><path d="M5.5 15H5a2 2 0 01-2-2V5a2 2 0 012-2h8a2 2 0 012 2v.5"/>',
  search: '<circle cx="11" cy="11" r="6.5"/><path d="M16 16l5 5"/><path d="M11 8.2l.6 1.4 1.4.6-1.4.6-.6 1.4-.6-1.4-1.4-.6 1.4-.6z" fill="currentColor" stroke="none"/>',
  key: '<circle cx="15.5" cy="8.5" r="4.5"/><path d="M12.3 11.7L3 21"/><path d="M5.5 18.5l2 2M8.5 15.5l2 2"/><path d="M15.5 6.5l.55 1.25 1.25.55-1.25.55-.55 1.25-.55-1.25-1.25-.55 1.25-.55z" fill="currentColor" stroke="none"/>',
  moon: '<path d="M20 14.5A8 8 0 119.5 4a6.5 6.5 0 0010.5 10.5z"/><path d="M17.5 3.5l.5 1.2 1.2.5-1.2.5-.5 1.2-.5-1.2-1.2-.5 1.2-.5z" fill="currentColor" stroke="none"/><circle cx="20.5" cy="9.5" r=".8" fill="currentColor" stroke="none"/>',
  sunny: '<circle cx="12" cy="12" r="3.8"/><path d="M12 3v2.2M12 18.8V21M3 12h2.2M18.8 12H21M5.6 5.6l1.6 1.6M16.8 16.8l1.6 1.6M5.6 18.4l1.6-1.6M16.8 7.2l1.6-1.6"/>',
  desktop: '<rect x="3" y="4.5" width="18" height="13" rx="2.5"/><path d="M8.5 21h7M12 17.5V21"/>',
  'eye-off': '<path d="M3 3l18 18"/><path d="M10.6 5.7A9.7 9.7 0 0112 5.5c6 0 9.5 6.5 9.5 6.5a14.3 14.3 0 01-2.1 3"/><path d="M6.2 6.4A15.4 15.4 0 002.5 12s3.5 6.5 9.5 6.5a9.5 9.5 0 004.1-.9"/><path d="M9.9 9.9a3 3 0 004.2 4.2"/>',
  'arrow-forward': '<path d="M5 12h14M14 7l5 5-5 5"/>',
  sparkles: '<path d="M9 3l1.1 3.2L13 7.5l-2.9 1.3L9 12l-1.1-3.2L5 7.5l2.9-1.3zM17.5 12l.9 2.6 2.6.9-2.6.9-.9 2.6-.9-2.6-2.6-.9 2.6-.9z"/><path d="M4.5 15.5l.5 1.3 1.3.5-1.3.5-.5 1.3-.5-1.3-1.3-.5 1.3-.5z" fill="currentColor" stroke="none"/>',
  mail: '<rect x="3" y="5.5" width="18" height="13" rx="2.5"/><path d="M4.5 7.5l7.5 5.5 7.5-5.5"/><path d="M18.5 2.5l.4 1 1 .4-1 .4-.4 1-.4-1-1-.4 1-.4z" fill="currentColor" stroke="none"/>',
  person: '<circle cx="12" cy="7.5" r="3.5"/><path d="M5 20c0-3.5 3-5.7 7-5.7s7 2.2 7 5.7"/><path d="M18.5 3l.4 1 1 .4-1 .4-.4 1-.4-1-1-.4 1-.4z" fill="currentColor" stroke="none"/>',
  'chat-group': '<path d="M12 3.5c4.7 0 8.5 3.2 8.5 7.2 0 4-3.8 7.2-8.5 7.2-.9 0-1.8-.1-2.6-.4L5 19.5l1-3.2c-1.6-1.3-2.5-3.4-2.5-5.6 0-4 3.8-7.2 8.5-7.2z"/><circle cx="8.5" cy="10.7" r="1" fill="currentColor" stroke="none"/><circle cx="12" cy="10.7" r="1" fill="currentColor" stroke="none"/><circle cx="15.5" cy="10.7" r="1" fill="currentColor" stroke="none"/>',
  'msg-up': '<path d="M12 3.5c4.7 0 8.5 3.2 8.5 7.2 0 4-3.8 7.2-8.5 7.2-.9 0-1.8-.1-2.6-.4L5 19.5l1-3.2c-1.6-1.3-2.5-3.4-2.5-5.6 0-4 3.8-7.2 8.5-7.2z"/><path d="M12 14.2V7.8"/><path d="M9.4 10.4L12 7.8l2.6 2.6"/>',
  'msg-down': '<path d="M12 3.5c4.7 0 8.5 3.2 8.5 7.2 0 4-3.8 7.2-8.5 7.2-.9 0-1.8-.1-2.6-.4L5 19.5l1-3.2c-1.6-1.3-2.5-3.4-2.5-5.6 0-4 3.8-7.2 8.5-7.2z"/><path d="M12 7.8v6.4"/><path d="M9.4 11.6l2.6 2.6 2.6-2.6"/>',
  'person-remove': '<circle cx="10" cy="7.5" r="3.2"/><path d="M3.5 19.5c0-3.2 2.8-5.3 6.5-5.3s6.5 2.1 6.5 5.3"/><path d="M16 10.5h5"/>',
  'person-heart': '<circle cx="10" cy="7.5" r="3.2"/><path d="M3.5 19.5c0-3.2 2.8-5.3 6.5-5.3s6.5 2.1 6.5 5.3"/><path d="M18.1 13.5l-2.5-2.4c-.7-.7-.7-1.9 0-2.5.6-.6 1.7-.6 2.5.1.8-.7 1.9-.7 2.5-.1.7.6.7 1.8 0 2.5z"/>',
  'group-active': '<circle cx="9" cy="7.5" r="3"/><circle cx="17" cy="8.5" r="2.2"/><path d="M2.5 19.5c0-3.3 2.9-5.5 6.5-5.5s6.5 2.2 6.5 5.5"/><path d="M17.5 14.2c2.3.3 4 2 4 4.3"/><path d="M21 2l-1.6 2.4h1.4L19.2 6.8"/>',
  'person-add': '<circle cx="10" cy="7.5" r="3.2"/><path d="M3.5 19.5c0-3.2 2.8-5.3 6.5-5.3s6.5 2.1 6.5 5.3"/><path d="M18.5 8v5M16 10.5h5"/>',
  flame: '<path d="M12 2.5c2.5 2.5 5.5 5.8 5.5 9.5a5.5 5.5 0 01-11 0c0-2.3 1.2-4.3 2.5-6 .3 1.2 1 2 2 2.5-.3-2 .2-4.2 1-6z"/><path d="M12 18.5c-1.4 0-2.5-1.1-2.5-2.5 0-1.2 1.2-2.5 2.5-3.8 1.3 1.3 2.5 2.6 2.5 3.8 0 1.4-1.1 2.5-2.5 2.5z"/>',
  crown: '<path d="M4.5 8l3.3 3L12 5.5 16.2 11l3.3-3-1.4 9.5H5.9z"/><path d="M6 20.5h12"/><circle cx="12" cy="13.5" r="1" fill="currentColor" stroke="none"/>',
  chip: '<rect x="7" y="7" width="10" height="10" rx="2"/><path d="M10 2.5v3M14 2.5v3M10 18.5v3M14 18.5v3M2.5 10h3M2.5 14h3M18.5 10h3M18.5 14h3"/><path d="M12 10.5l.4 1 1 .4-1 .4-.4 1-.4-1-1-.4 1-.4z" fill="currentColor" stroke="none"/>',
  memory: '<rect x="3" y="7" width="18" height="9" rx="2"/><path d="M7 16v3M12 16v3M17 16v3"/><path d="M7 10.5v2M10.3 10.5v2M13.7 10.5v2M17 10.5v2"/>',
  trophy: '<path d="M8 4h8v6a4 4 0 01-8 0z"/><path d="M8 5.5H4.5c0 3 1.5 4.6 3.5 4.8M16 5.5h3.5c0 3-1.5 4.6-3.5 4.8"/><path d="M12 14v3.5"/><path d="M8.5 20.5c0-1.7 1.6-3 3.5-3s3.5 1.3 3.5 3z"/>',
  github: '<path d="M12 2C6.477 2 2 6.477 2 12c0 4.42 2.865 8.166 6.839 9.489.5.092.682-.217.682-.482 0-.237-.009-.866-.013-1.7-2.782.604-3.369-1.34-3.369-1.34-.454-1.156-1.11-1.464-1.11-1.464-.908-.62.069-.607.069-.607 1.003.07 1.531 1.03 1.531 1.03.892 1.529 2.341 1.087 2.91.831.092-.646.35-1.086.636-1.337-2.22-.253-4.555-1.11-4.555-4.943 0-1.091.39-1.984 1.029-2.683-.103-.253-.446-1.27.098-2.647 0 0 .84-.269 2.75 1.025A9.578 9.578 0 0112 6.836a9.59 9.59 0 012.504.337c1.909-1.294 2.747-1.025 2.747-1.025.546 1.377.203 2.394.1 2.647.64.699 1.028 1.592 1.028 2.683 0 3.842-2.339 4.687-4.566 4.935.359.309.678.919.678 1.852 0 1.336-.012 2.415-.012 2.743 0 .267.18.578.688.48C19.138 20.163 22 16.418 22 12c0-5.523-4.477-10-10-10z" fill="currentColor" stroke="none"/>',
}
</script>

<template>
  <svg class="svg-icon" :width="size" :height="size" viewBox="0 0 24 24"
    fill="none" :stroke="color || 'currentColor'" stroke-width="1.5"
    stroke-linecap="round" stroke-linejoin="round"
    v-html="ICONS[name] || ''" />
</template>

<style scoped>
.svg-icon {
  flex-shrink:0;
  display:inline-block;
  vertical-align:middle
}
</style>
