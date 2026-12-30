'use strict';
(() => {
  const paths = {
    dashboard:'<rect x="6" y="6" width="19" height="19" rx="5"/><rect x="35" y="6" width="19" height="19" rx="5"/><rect x="6" y="35" width="19" height="19" rx="5"/><rect x="35" y="35" width="19" height="19" rx="5"/>',
    logs:'<rect x="6" y="9" width="48" height="42" rx="7"/><path d="M15 22L24 30 15 38M31 38H43"/>',
    plugins:'<path d="M21 15V11a7 7 0 1 1 14 0v4H47V27H50a6 6 0 1 1 0 12H47V54H34V51a6 6 0 0 0-12 0V54H7V39H10a6 6 0 1 0 0-12H7V15Z"/>',
    module:'<path d="M30 4L55 17V43L30 56 5 43V17ZM5 17L30 30 55 17M30 30V56M17 11L42 24"/>',
    launch:'<path d="M24 11H13Q7 11 7 17V46Q7 52 13 52H43Q49 52 49 46V35M34 7H53V26M52 8L25 35"/>',
    database:'<ellipse cx="30" cy="14" rx="21" ry="9"/><path d="M9 14V46C9 59 51 59 51 46V14M9 30C9 43 51 43 51 30"/>',
    openapi:'<path d="M17 15L3 30 17 45M43 15L57 30 43 45M36 7L24 53"/>',
    statistics:'<path d="M7 6V48Q7 53 12 53H54M19 39V31M33 39V10M47 39V20"/>',
    market:'<path d="M8 28V52H52V28M4 21L11 7H49L56 21C56 33 39 33 39 21C39 33 21 33 21 21C21 33 4 33 4 21ZM23 52V39H37V52"/>',
    config:'<circle cx="21" cy="15" r="6"/><circle cx="41" cy="30" r="6"/><circle cx="21" cy="45" r="6"/><path d="M6 15H15M27 15H54M6 30H35M47 30H54M6 45H15M27 45H54"/>',
    update:'<path d="M30 40V6M16 20L30 6 44 20M7 36V47Q7 53 13 53H47Q53 53 53 47V36"/>',
    message:'<path d="M32 6H29C14 6 5 15.7 5 28.5 5 42 15 49 39 57L37 48C48 46 55 39 55 27.5 55 15 45 6 32 6Z"/>',
    messageOn:'<path fill="currentColor" d="M32 6H29C14 6 5 15.7 5 28.5 5 42 15 49 39 57L37 48C48 46 55 39 55 27.5 55 15 45 6 32 6Z"/><g fill="white" stroke="none"><circle cx="21.5" cy="26" r="3"/><circle cx="38" cy="26" r="3"/></g>',
    bars:'<rect x="6" y="26" width="11" height="27" rx="5"/><rect x="25" y="6" width="11" height="47" rx="5"/><rect x="44" y="17" width="11" height="36" rx="5"/>',
    person:'<path d="M19 6L21 11A13 13 0 1 0 32 6ZM8 56C8 44 17 39 25 39L30 44 35 39C44 39 52 45 52 56Z"/>',
    personOn:'<path fill="currentColor" d="M19 6L21 11A13 13 0 1 0 32 6ZM8 56C8 44 17 39 25 39L30 44 35 39C44 39 52 45 52 56Z"/>',
    friend:'<circle cx="30" cy="17" r="12"/><path d="M32 35Q12 33 7 50Q6 54 10 54H28M45 36V54M36 45H54"/>',
    search:'<circle cx="25" cy="25" r="20"/><path d="M39 40L54 55"/>',
    plus:'<path d="M5 30H55M30 5V55"/>',
    pc:'<rect x="4" y="6" width="52" height="38" rx="5"/><path d="M25 45V53M35 45V53M15 53H45"/>',
    arrow:'<path d="M19 6L43 30 19 54"/>',
    back:'<path d="M42 6L18 30 42 54"/>',
    check:'<path d="M9 31L24 46 52 14"/>',
    close:'<path d="M12 12L48 48M12 48L48 12"/>',
    refresh:'<path d="M50 26A20 20 0 1 0 49 38M50 9V26H34"/>',
    copy:'<rect x="19" y="19" width="34" height="34" rx="6"/><path d="M11 41Q6 40 6 35V12Q6 6 12 6H35Q40 6 41 11"/>',
    lock:'<rect x="10" y="25" width="40" height="29" rx="7"/><path d="M18 24V17A12 12 0 1 1 42 17V24M30 37V42"/>',
    eye:'<path d="M3 30Q30 -9 57 30Q30 69 3 30Z"/><circle cx="30" cy="30" r="9"/>',
    hide:'<path d="M5 23C14 47 46 47 55 23M16 37L10 45M44 37L50 45M30 41V50"/>',
    folder:'<path d="M5 19Q5 10 12 10H23L31 18H49Q55 18 55 25V45Q55 51 49 51H11Q5 51 5 45ZM6 25H54"/>',
    people:'<circle cx="23" cy="18" r="12"/><path d="M5 52C5 29 41 29 41 52ZM40 10Q55 20 40 28M44 35Q56 39 55 51H49"/>',
    groupAvatar:'<g transform="scale(2.5)"><circle cx="9" cy="8" r="3.2"/><path d="M3.5 19.5c0-3 2.5-5 5.5-5s5.5 2 5.5 5"/><circle cx="16.5" cy="9" r="2.4"/><path d="M16.5 14.5c2.6 0 4.5 1.8 4.5 4.2"/><path d="M19.5 3l.4 1 1 .4-1 .4-.4 1-.4-1-1-.4 1-.4z" fill="currentColor" stroke="none"/></g>',
    mute:'<path d="M7 7L53 54M10 36L6 44H42M15 26V34M18 14Q38 2 45 23V31L51 39M26 50Q31 56 36 50M30 6V10"/>',
    pin:'<g transform="rotate(40 30 30)"><path d="M16 8H44M20 8V24L12 33V37H48V33L40 24V8M30 37V55"/></g>',
    bot:'<rect x="6" y="15" width="48" height="37" rx="15"/><path d="M30 7V14M21 29V33M39 29V33M25 42Q30 45 35 42"/>',
    more:'<circle cx="11" cy="30" r="2.5"/><circle cx="30" cy="30" r="2.5"/><circle cx="49" cy="30" r="2.5"/>'
  };
  window.icon = (name, size=48, weight=4, unit='rem') => {
    const length = unit==='px' ? size+'px' : size/100+'rem';
    return `<i class="ico" aria-hidden="true" style="width:${length};height:${length}"><svg viewBox="0 0 60 60" fill="none" stroke="currentColor" stroke-width="${weight}" stroke-linecap="round" stroke-linejoin="round">${paths[name] || ''}</svg></i>`;
  };
})();
