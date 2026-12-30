// Reuse the offline Marked lexer shipped with this framework. Never inject its
// HTML output into the chat WebView, which also hosts the native app bridge.
import {Z as Marked} from './markdown.js';
import {hasTex,texExtensions,texMarkup,texSummary,typeset} from './tex.js';

const parser = new Marked({breaks:true, gfm:true});
// QQ also logs standalone image lines with escaped parentheses and URL colon.
parser.use({extensions:[...texExtensions,{
    name:'qqEscapedImage', level:'block',
    start(src) { return src.match(/(?:^|\n)(?=!\[[^\]\n]*\]\\\()/)?.index; },
    tokenizer(src) {
        const m = src.match(/^!\[([^\]\n]*#\d+px[ \t]+#\d+px[^\]\n]*)\]\\\((https?\\?:\/\/[^\s<>\\]+)\\\)\\?[ \t]*(?:\n|$)/i);
        if (m) return {type:'image',raw:m[0],text:m[1],href:m[2].replace('\\:',':')};
    }
},{
    // Older framework records can put an attachment before its caption or keyboard.
    name:'mediaLabel', level:'inline',
    start(src) { return src.search(/\[(?:图片|媒体|media|语音|视频|文件)\]/i); },
    tokenizer(src) {
        const m = src.match(/^\[(图片|媒体|media|语音|视频|文件)\](?:\[\1\])*[ \t]*((?:https?:\/\/|\/api\/media\/)[^<>\s]+)/i);
        if (m) return {type:'mediaLabel',raw:m[0],text:m[1],href:m[2]};
    }
}]});
const esc = value => App.esc(value);
const decode = value => String(value).replace(/&(?:amp|lt|gt|quot|apos|#39);/g,
    m => ({'&amp;':'&','&lt;':'<','&gt;':'>','&quot;':'"','&apos;':"'",'&#39;':"'"})[m]);

function urlForLink(value) {
    if (typeof value !== 'string' || value.length > 8192 || !/^https?:\/\//i.test(value)) return '';
    try {
        const url = new URL(value);
        if (!url.username && !url.password && url.host && url.hostname !== location.hostname) return url.href;
    } catch (_) { /* Keep the caption of malformed links. */ }
    return '';
}

// QQ download links have no filename extension. Check the parsed host, not URL parameters.
const qqImageHost = host => ['multimedia.nt.qq.com.cn','qqbot.ugcimg.cn','gchat.qpic.cn'].includes(host);
function imageLink(value) {
    if (!value || value.length>8192) return false;
    try {
        const u = new URL(value);
        if (u.username || u.password || u.port || !/^https?:$/.test(u.protocol)) return false;
        if (/\.(?:mp4|mov|webm|mp3|wav|silk|ogg|amr|m4a|aac|zip|pdf)$/i.test(u.pathname)) return false;
        if (qqImageHost(u.hostname)) return true;
        return u.protocol==='https:' && /\.(?:qpic\.cn|qlogo\.cn|myqcloud\.com|gtimg\.cn|qq\.com)$/.test(u.hostname)
            && (/\.(?:jpe?g|png|gif|webp|avif)$/i.test(u.pathname) || /^image\//i.test(u.searchParams.get('response-content-type') || ''));
    } catch (_) { return false; }
}

function control(label, action, value = '', style = '') {
    return `<button type="button" class="ec-control ${style}" data-act="${action}" data-value="${esc(value)}">${esc(label)}</button>`;
}

function mentionLabel(id, names) {
    const name = names?.get(id);
    return '@'+(name && name !== id ? name : id.length > 12 ? id.slice(0,5)+'…'+id.slice(-4) : id);
}

function qqText(value, names) {
    let offset = 0, body = '';
    for (const m of value.matchAll(/<@!?([^<>\s]{1,128})>|<qqbot-cmd-input\b([^<>\n]{0,4096})\/?>/gi)) {
        body += esc(value.slice(offset,m.index));
        offset = m.index + m[0].length;
        if (m[1]) {
            body += control(mentionLabel(m[1],names),'mention',m[1]);
        } else {
            const fields = {};
            for (const attr of m[2].matchAll(/\b(text|show)\s*=\s*(?:"([^"]*)"|'([^']*)')/gi)) {
                fields[attr[1].toLowerCase()] = decode(attr[2] ?? attr[3]);
            }
            body += fields.text ? control(fields.show || fields.text, 'command', fields.text) : esc(fields.show || m[0]);
        }
    }
    return body + esc(value.slice(offset));
}

function picture(token, renderPhoto) {
    const href = decode(token.href);
    const size = token.text.match(/#(\d{1,6})px\s*#(\d{1,6})px/i);
    const label = (size ? token.text.replace(size[0],'') : token.text).trim() || '图片';
    const photo = renderPhoto(href,label,Number(size?.[1]),Number(size?.[2]));
    if (photo) return photo;
    const link = urlForLink(href);
    return link ? control('查看图片 · '+label,'link',link) : esc('['+label+']');
}

function markdown(text, names, renderPhoto) {
    function render(tokens) {
        return tokens.map(t => {
            const inner = () => t.tokens ? render(t.tokens) : qqText(t.text || '',names);
            switch (t.type) {
                case 'space': return '';
                case 'br': return '<br>';
                case 'latexInline': case 'latexBlock': return texMarkup(t);
                case 'hr': return '<hr>';
                case 'paragraph': return `<p>${inner()}</p>`;
                case 'heading': return `<h${t.depth}>${inner()}</h${t.depth}>`;
                case 'strong': case 'em': case 'del': case 'blockquote':
                    return `<${t.type}>${inner()}</${t.type}>`;
                case 'codespan': return `<code>${esc(t.text)}</code>`;
                case 'code': return `<pre><code>${esc(t.text)}</code></pre>`;
                case 'list': {
                    const tag = t.ordered ? 'ol' : 'ul';
                    return `<${tag}${t.ordered ? ' start="'+Number(t.start)+'"' : ''}>` +
                        t.items.map(item => `<li>${item.task ? (item.checked ? '☑ ' : '☐ ') : ''}${render(item.tokens)}</li>`).join('') + `</${tag}>`;
                }
                case 'table': {
                    const row = (cells, tag) => '<tr>' + cells.map(c => `<${tag}>${render(c.tokens)}</${tag}>`).join('') + '</tr>';
                    return `<div class="ec-table"><table><thead>${row(t.header,'th')}</thead><tbody>${t.rows.map(r=>row(r,'td')).join('')}</tbody></table></div>`;
                }
                case 'image': return picture(t,renderPhoto);
                case 'mediaLabel':
                    if (t.text==='语音') return ElainaVoice.render(decode(t.href));
                    return /^(?:图片|媒体|media)$/i.test(t.text) ? renderPhoto(decode(t.href)) || '[图片]' : '['+t.text+']';
                case 'link': {
                    const href = urlForLink(decode(t.href));
                    if (/^<?https?:\/\//i.test(t.raw) && imageLink(href)) return renderPhoto(href) || '[图片]';
                    return href ? control(t.text || href, 'link', href) : esc(t.text);
                }
                case 'html': return qqText(t.text,names);
                case 'text': return inner();
                default: return esc(t.text ?? t.raw);
            }
        }).join('');
    }
    return render(parser.lexer(text));
}

function parse(value) {
    if (typeof value !== 'string') return value;
    try { return JSON.parse(value); } catch (_) { return null; }
}

// Some QQ group events put a virtual ID in the text and a different ID in mentions.
function botMentions(raw, content, groupId) {
    const payload = parse(raw), data = payload?.d || payload;
    const group = data?.group_openid || data?.group_id;
    if (group && String(group) !== groupId) return [];
    const mentions = data?.mentions;
    if (!Array.isArray(mentions)) return [];
    const mine = mentions.filter(m => m?.is_you === true && m.scope !== 'all');
    if (!mine.length) return [];
    const ids = new Set(Array.from(content.matchAll(/<@!?([^<>\s]{1,128})>/g), m => m[1]));
    if (ids.size === 1 && mine.length === mentions.length) return [...ids];
    // In a mixed mention, never infer the target from position or the bot flag.
    return mine.flatMap(m => [m.id,m.member_openid,m.union_openid,m.user_openid])
        .filter(Boolean).map(String).filter(id => ids.has(id));
}

function keyButton(button) {
    const render = button?.render_data || button;
    const label = render?.label || button?.text || render?.visited_label;
    if (typeof label !== 'string') return '';
    if (!button.action && button.type == null) return control(label,'label');
    const action = button.action || button;
    const style = Number(render.style) === 0 ? 'ec-key-neutral' : '';
    const type = Number(action.type);
    if (type === 0) {
        const link = urlForLink(action.data);
        if (link) return control(label,'link',link,style);
    }
    if (type === 2 && typeof action.data === 'string' && action.data.trim()) {
        return control(label,'command',action.data,style);
    }
    return control(label,'qq-only', type === 4 ? '订阅' : type === 1 ? '回调' : '此',style);
}
function keyrow(html) {
    return html ? `<div class="ec-keyrow">${html}</div>` : '';
}
function keyboard(value) {
    const raw = parse(value);
    const board = parse(raw?.keyboard ?? raw?.d?.keyboard ?? raw);
    const rows = board?.content?.rows ?? board?.rows ?? board;
    if (!Array.isArray(rows)) return '';
    return rows.map(r => {
        const buttons = r?.buttons ?? r;
        return Array.isArray(buttons) ? keyrow(buttons.map(keyButton).join('')) : '';
    }).join('');
}

function keyboardPreview(labels) {
    if (labels.startsWith('{') || labels.startsWith('[')) {
        const structured = keyboard(labels);
        if (structured) return structured;
    }
    // Match the Web panel: double pipes separate rows, single pipes separate buttons.
    return labels.split(' || ').map(row => keyrow(row.split('|')
        .map(label => label.trim()).filter(Boolean)
        .map(label => control(label,'label')).join(''))).join('');
}

function body(message, text, names, renderPhoto) {
    if (!text && !message.keyboard) return '';
    let board = '', pending = false;
    // Prefer the original actions over the log's label-only preview.
    const footer = text.match(/(?:^|\n)[ \t]*\[keyboard\][ \t]*([^\n]*)\s*$/i);
    if (footer || message.keyboard) {
        const labels = footer?.[1]?.trim() || '';
        if (footer) text = text.slice(0,footer.index).trimEnd();
        board = keyboard(message.keyboard || message.raw_message);
        if (!board) {
            board = keyboardPreview(labels);
            pending = !!(message.raw_available && message.date && message.id && !message.raw_message);
        }
    }
    let html = '';
    if (text) {
        // Keep ordinary chat and command lines as typed, including indentation.
        const rich = board || /(?:^|\n) {0,3}(?:#{1,6}\s|>|[-+*]\s|\d+\.\s|---|~~~)|[`*_~]|\]\\?\(|<@!?[^<>\s]+>|<qqbot-cmd-input\b|https?:\/\/|\n\s*\|?[-:]{3,}\s*\|/i.test(text);
        if (!rich && !hasTex(text) && !text.includes('[语音]/api/media/')) html = esc(text);
        else {
            try {
                const content = markdown(text,names,renderPhoto);
                html = content ? `<div class="ec-markdown">${content}</div>` : esc(text);
            } catch (_) { html = esc(text); }
        }
    }
    if (board || pending) html += `<div class="ec-keyboard"${pending ? ' data-pending' : ''}>${board}</div>`;
    return html;
}

// Chat list previews can end halfway through a Markdown image URL.
function summary(value, names = App.botNames) {
    const card=typeof value==='string' && value[0]==='[' && window.ElainaComposer?.preview(value);
    if (card) return card.summary;
    const forward = typeof value==='string' && value.includes('的聊天记录]') && window.ElainaRecords?.parse(value);
    if (forward) return (forward.prefix?forward.prefix+' ':'')+'['+forward.title+']';
    const content = String(value || '')
        .replace(/\r\n?/g,'\n')
        .replace(/(?:^|\n)\[keyboard\].*$/i, s=>s.startsWith('\n')?'':'[按钮]')
        .replace(/!\[[^\]\n]*\]\\?\([^\n)]*(?:\\?\)\\?|$)/gm,'[图片]');
    return texSummary(content)
        .replace(/\[([^\]\n]+)\]\(https?:\/\/[^\n)]*(?:\)|$)/gi,'$1')
        .replace(/(\[(?:图片|媒体|media|语音|视频|文件)\])[ \t]*(?:https?:\/\/|\/api\/media\/)[^\s<>]+/gi,'$1')
        .replace(/<?(https?:\/\/[^\s<>]+)>?/gi,(raw,url)=>imageLink(url)?'[图片]':raw)
        .replace(/<qqbot-cmd-input\b([^<>]*)\/?>/gi, (_,args) =>
            args.match(/\bshow\s*=\s*(['"])(.*?)\1/i)?.[2] || args.match(/\btext\s*=\s*(['"])(.*?)\1/i)?.[2] || '[指令]')
        .replace(/<@!?([^<>\s]{1,128})>/g, (_,id)=>mentionLabel(id,names))
        .replace(/(^|\n)[ \t]*(?:>+[ \t]*|#{1,6}[ \t]+)/g,' ')
        .replace(/(\*\*|__|~~)(.+?)\1/g,'$2').trim();
}

window.ElainaRich = {body,keyboard,summary,botMentions,qqImageHost,imageLink,typeset};
