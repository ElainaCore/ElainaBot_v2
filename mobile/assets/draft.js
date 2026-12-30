// Ordinary typing and IME composition stay native. Only mentions are non-editable nodes.
window.ElainaDraft = function(field, names, changed, submit) {
    'use strict';
    let saved, enterDown = false;
    const selection = () => {
        const s = getSelection();
        if (!s.rangeCount) return;
        const range = s.getRangeAt(0);
        if (field.contains(range.commonAncestorContainer)) return range.cloneRange();
    };
    function end() {
        const range = document.createRange();
        range.selectNodeContents(field);
        if (field.lastChild?.nodeName==='BR') range.setEndBefore(field.lastChild);
        range.collapse(false);
        return range;
    }
    function ensureLastLine() {
        if (field.textContent.endsWith('\n') && field.lastChild?.nodeName!=='BR')
            field.append(document.createElement('br'));
    }
    function read() {
        // A trailing BR only draws the caret after a final newline. Never send it.
        return Array.from(field.childNodes, node => node.dataset?.mention || node.textContent).join('');
    }
    function parts(value) {
        const fragment = document.createDocumentFragment();
        let start = 0;
        for (const m of value.matchAll(/<@!?([^<>\s]{1,128})>/g)) {
            if (start<m.index) fragment.append(value.slice(start,m.index));
            const chip = document.createElement('span');
            chip.className = 'ec-draft-mention';
            chip.contentEditable = 'false';
            chip.dataset.mention = m[0];
            chip.textContent = '@'+(names.get(m[1]) || m[1]);
            fragment.append(chip);
            start = m.index+m[0].length;
        }
        if (start<value.length) fragment.append(value.slice(start));
        return fragment;
    }
    function place(range) {
        saved = range.cloneRange();
        if (document.activeElement!==field) return;
        const s = getSelection();
        s.removeAllRanges();
        s.addRange(range);
        if (field.scrollHeight>field.clientHeight) {
            const box = field.getBoundingClientRect(), caret = range.getBoundingClientRect();
            if (!caret.height || (field.textContent.endsWith('\n') && range.compareBoundaryPoints(Range.START_TO_START,end())===0))
                field.scrollTop = field.scrollHeight;
            else if (caret.bottom>box.bottom) field.scrollTop += caret.bottom-box.bottom;
            else if (caret.top<box.top) field.scrollTop -= box.top-caret.top;
        }
    }
    function mentionQuery() {
        const range = selection();
        if (!range?.collapsed || document.activeElement!==field) return;
        let node=range.startContainer, offset=range.startOffset, query='';
        if (node===field) {
            node=field.childNodes[offset-1];
            offset=node?.length;
        }
        // IMEs can split a single query across several text nodes. Never cross a
        // chip or a line break, or interpret the visible @ inside an existing chip.
        while (node?.nodeType===Node.TEXT_NODE && node.parentNode===field) {
            const prefix=node.data.slice(0,offset);
            const at=Math.max(prefix.lastIndexOf('@'),prefix.lastIndexOf('＠'));
            query=prefix.slice(at+1)+query;
            if (query.length>128 || /[\n\r]/.test(query)) return;
            if (at!==-1) {
                if (/^\s/.test(query)) return;
                range.setStart(node,at);
                return {query,range};
            }
            node=node.previousSibling;
            offset=node?.length;
        }
    }
    function insert(value,focus=true,replace) {
        // While the emoji panel is open WebView can retain an old, unfocused selection.
        const bookmark = saved && field.contains(saved.commonAncestorContainer) ? saved.cloneRange() : null;
        const range = replace || (document.activeElement===field ? selection() : bookmark) || bookmark || end();
        if (!field.contains(range.commonAncestorContainer)) return;
        const fragment = parts(value.replace(/\r\n?/g,'\n'));
        const last = fragment.lastChild;
        if (!last) return;
        if (focus) field.focus({preventScroll:true});
        range.deleteContents();
        range.insertNode(fragment);
        if (last.nodeType===Node.TEXT_NODE) range.setStart(last,last.length);
        else range.setStartAfter(last);
        range.collapse(true);
        ensureLastLine();
        place(range);
        changed();
    }
    field.addEventListener('blur',()=>{
        saved = selection() || saved;
        enterDown = false;
    });
    field.addEventListener('input',()=>{
        saved = selection();
        changed();
    });
    field.addEventListener('paste',e=>{
        e.preventDefault();
        insert(e.clipboardData.getData('text/plain'));
    });
    field.addEventListener('keydown',e=>{
        if (e.key!=='Enter' || e.isComposing || e.keyCode===229) return;
        e.preventDefault();
        if (e.repeat) return;
        enterDown = true;
        if (e.ctrlKey) submit();
        else insert('\n');
    });
    field.addEventListener('keyup',e=>{ if (e.key==='Enter') enterDown = false; });
    field.addEventListener('beforeinput',e=>{
        if (e.isComposing || !e.cancelable) return;
        // Soft keyboards can issue a line break without a corresponding keydown.
        if (e.inputType==='insertLineBreak' || e.inputType==='insertParagraph' ||
            (e.inputType==='insertText' && /^[\r\n]+$/.test(e.data))) {
            e.preventDefault();
            if (!enterDown) insert('\n');
        }
    });
    return {
        insert, mentionQuery,
        focus() {
            if (document.activeElement===field) return;
            const range=saved && field.contains(saved.commonAncestorContainer) ? saved.cloneRange() : end();
            field.focus({preventScroll:true});
            place(range);
        },
        get value() { return read(); },
        set value(text) {
            field.replaceChildren(parts(text));
            ensureLastLine();
            place(end());
            changed();
        }
    };
};
