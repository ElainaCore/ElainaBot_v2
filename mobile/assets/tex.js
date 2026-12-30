// Match the Web panel's MessageContent delimiters before Marked handles escapes,
// links, emphasis or line breaks inside a formula.
const start = /\$|\\(?:[([]|(?:begin|(?:eq)?ref)\s*\{)/;
const block = /^(?:\$\$|\\(?:\[|begin\s*\{))/;
const closes = {'$':'$', '$$':'$$', '\\(':'\\)', '\\[':'\\]'};
export const hasTex = text => start.test(text);

function formulaAt(source) {
    const text = source.slice(0,16384);
    const ref = /^\\(?:eq)?ref\s*\{[^{}\n]+\}/.exec(text);
    if (ref) return {raw:ref[0],formula:ref[0],display:false};
    const match = /^(?:\$\$?|\\[([]|\\begin\s*\{([A-Za-z]+\*?)\})/.exec(text);
    if (!match) return;
    const [open,environment] = match, single = open==='$';
    if (single && /^\s/.test(text[1])) return;
    const close = closes[open] || `\\end{${environment}}`;
    const tokens = /\\(?:verb\*?(?![A-Za-z])\S|(?:begin|end)\s*\{[A-Za-z]+\*?\}|[^\n])|\$\$?|[{}%\n]/g;
    tokens.lastIndex = open.length;
    let depth = 0, nested = 0, token;
    while ((token=tokens.exec(text))) {
        const part = token[0];
        if (single && part==='\n') return;
        if (part.startsWith('\\verb') && part.length>5) {
            const end = text.indexOf(part[part.length-1],tokens.lastIndex);
            if (end<0 || text.slice(tokens.lastIndex,end).includes('\n')) return;
            tokens.lastIndex = end+1;
        } else if (part==='%' && !single) {
            const end = text.indexOf('\n',tokens.lastIndex);
            if (end>=0) tokens.lastIndex=end+1;
        } else if (part==='{') depth++;
        else if (part==='}') depth=Math.max(0,depth-1);
        else if (environment && part.replace(/\s/g,'')===`\\begin{${environment}}`) nested++;
        else if (part===close || (environment && part.replace(/\s/g,'')===close)) {
            if (nested) { nested--; continue; }
            if (depth) continue;
            const inner = text.slice(open.length,token.index);
            if (!inner.trim() || (single && (/\s$/.test(inner) || /\d/.test(text[tokens.lastIndex])))) return;
            const raw = text.slice(0,tokens.lastIndex);
            return {raw,formula:environment ? raw : inner,display:!single && open!=='\\('};
        }
    }
}

export const texExtensions = [{
    name:'latexBlock', level:'block',
    start:source => /(?:^|\n)(?= {0,3}(?:\$\$|\\(?:\[|begin\s*\{)))/.exec(source)?.index,
    tokenizer(source) {
        const offset = /^ {0,3}/.exec(source)[0].length;
        const body = source.slice(offset);
        if (!block.test(body)) return;
        const token = formulaAt(body);
        if (!token) return;
        const rest = /^[ \t]*(?:\n|$)/.exec(body.slice(token.raw.length));
        if (rest) return {...token,type:'latexBlock',raw:source.slice(0,offset+token.raw.length+rest[0].length)};
    }
},{
    name:'latexInline', level:'inline',
    start:source => source.search(start),
    tokenizer(source) {
        const token = formulaAt(source);
        if (!token) return;
        const raw = source.slice(token.raw.length)==='\\' ? source : token.raw;
        return {...token,type:'latexInline',raw,fallback:token.raw};
    }
}];

// Text-only plugin notices should wrap like Chinese chat text. An SVG would
// force a whole sentence onto a single line. Leave all other TeX to MathJax.
const tags = {text:'span',textrm:'span',textbf:'b',textit:'i',emph:'i',underline:'u'};
function styledText(formula) {
    if (!/^\\(?:text|emph|underline)/.test(formula)) return;
    let pos=0, plain='', html='';
    function group(depth) {
        if (depth>24) return false;
        while (pos<formula.length) {
            if (formula[pos]==='}') { pos++; return depth>0; }
            const rest=formula.slice(pos);
            const cmd=/^\\(textcolor|textbf|textit|textrm|text|emph|underline)\s*\{/.exec(rest);
            if (cmd) {
                pos+=cmd[0].length;
                const tag=tags[cmd[1]] || 'span';
                let style='';
                if (cmd[1]==='textcolor') {
                    const color=/^\s*(#[\da-f]{3,8}|[a-z]{1,24})\s*\}\s*\{/i.exec(formula.slice(pos));
                    if (!color || !CSS.supports('color',color[1])) return false;
                    style=` style="color:${color[1]}"`;
                    pos+=color[0].length;
                }
                html+=`<${tag}${style}>`;
                if (!group(depth+1)) return false;
                html+=`</${tag}>`;
            } else {
                if (!depth) return false;
                const text=/^(?:\\([%&#_${} ])|([^\\{}$^_~%]+))/.exec(rest);
                if (!text) return false;
                const part=text[1] || text[2];
                pos+=text[0].length;
                plain+=part;
                html+=App.esc(part);
            }
        }
        return depth===0;
    }
    return group(0) && plain ? {plain,html} : null;
}

export function texMarkup(token) {
    const tag=token.type==='latexBlock' ? 'div':'span';
    const display=token.display ? ' md-latex-display':'';
    const text=styledText(token.formula);
    if (text) return `<${tag} class="ec-tex-text${display}">${text.html}</${tag}>`;
    const fallback=App.esc(token.fallback || token.raw.trimEnd());
    return `<${tag} class="ec-tex-math${display}" data-message-latex="${App.esc(token.formula)}">${fallback}</${tag}>`;
}

export function texSummary(value) {
    if (!hasTex(value)) return value;
    const scan=/`+[^`\n]*`+|\\[$\\]|\$|\\(?:[([]|(?:begin|(?:eq)?ref)\s*\{)/g;
    let result='', from=0, match;
    while ((match=scan.exec(value))) {
        const token=formulaAt(value.slice(match.index));
        if (!token) continue;
        result+=value.slice(from,match.index)+(styledText(token.formula)?.plain || '[公式]');
        from=scan.lastIndex=match.index+token.raw.length;
    }
    return result+value.slice(from);
}

// Each message gets a separate MathJax document, as in the panel. The bundled
// renderer sanitizes the SVG. Keep the escaped original if rendering fails.
export async function typeset(root) {
    const nodes=[...root.querySelectorAll('[data-message-latex]')];
    if (!nodes.length) return;
    try {
        const {typesetMessageLatex}=await import('./message-latex.js');
        const live=nodes.filter(node=>node.isConnected);
        if (live.length) typesetMessageLatex(live);
    } catch (_) {
        for (const node of nodes) node.classList.add('md-latex-error');
    }
}
