(function (root, factory) {
  const markdownItFactory = root.markdownit
    || (typeof module === 'object' && module.exports
      ? require('./vendor/markdown-it-15.0.1.min.js')
      : null);
  const api = factory(markdownItFactory);
  if (typeof module === 'object' && module.exports) module.exports = api;
  root.ChatroomMarkdown = api;
})(typeof globalThis !== 'undefined' ? globalThis : this, function (markdownItFactory) {
  'use strict';

  function escapeHtml(value) {
    return String(value ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function stripMarkdownImages(text) {
    return text.replace(/!\[([^\]]*)\]\((?:[^()]|\([^)]*\))*\)/g, '$1');
  }

  function stripUnsafeLinks(text) {
    return text.replace(
      /\[([^\]]+)\]\(\s*(?:javascript|vbscript|file|data):(?:[^()]|\([^)]*\))*\)/gi,
      '$1',
    );
  }

  const parser = markdownItFactory
    ? markdownItFactory({
        html: false,
        breaks: true,
        linkify: true,
        typographer: false,
      }).disable(['image', 'strikethrough'])
    : null;

  if (parser) {
    // In chat, quoted lines need a marker and list continuations need item indentation.
    // markdown-it checks these terminators before accepting a lazy continuation.
    parser.block.ruler.before('paragraph', 'chat_block_end', (state, line, endLine, silent) => {
      if (!silent || !state.env.chatParagraphs) return false;
      if (state.parentType === 'blockquote') return true;
      return state.parentType === 'paragraph' && state.listIndent >= 0
        && state.sCount[line] < state.blkIndent;
    }, { alt: ['blockquote', 'paragraph'] });

    // Empty layout spans indent explicit breaks without changing copied text.
    for (const type of ['softbreak', 'hardbreak']) {
      const defaultBreak = parser.renderer.rules[type];
      parser.renderer.rules[type] = (tokens, index, options, env, renderer) =>
        defaultBreak(tokens, index, options, env, renderer)
        + (env.indentLineBreaks ? '<span class="line-indent" aria-hidden="true"></span>' : '');
    }
    const CJK_TEXT_RE = /[\p{Script=Han}\p{Script=Hiragana}\p{Script=Katakana}\p{Script=Hangul}]/u;
    const isMdWhiteSpace = ch => !ch || parser.utils.isWhiteSpace(ch.codePointAt(0));
    const isMdPunct = ch => Boolean(ch)
      && (parser.utils.isMdAsciiPunct(ch.codePointAt(0)) || parser.utils.isPunctChar(ch));
    const isNonAsciiPunct = ch => isMdPunct(ch) && ch.codePointAt(0) > 0x7F;
    const isWordChar = ch => Boolean(ch) && !isMdWhiteSpace(ch) && !isMdPunct(ch);

    function charBefore(src, pos) {
      if (pos <= 0) return '';
      const low = src.charCodeAt(pos - 1);
      if ((low & 0xFC00) === 0xDC00 && pos >= 2) {
        const high = src.charCodeAt(pos - 2);
        if ((high & 0xFC00) === 0xD800) return src.slice(pos - 2, pos);
      }
      return src[pos - 1];
    }

    function charAfter(src, pos, posMax) {
      if (pos >= posMax) return '';
      const high = src.charCodeAt(pos);
      if ((high & 0xFC00) === 0xD800 && pos + 1 < posMax) {
        const low = src.charCodeAt(pos + 1);
        if ((low & 0xFC00) === 0xDC00) return src.slice(pos, pos + 2);
      }
      return src[pos];
    }

    // CommonMark rejects emphasis boundaries where punctuation/symbols touch
    // non-whitespace text (e.g. **第一顿：**35, 2026**（重要）**, 价格**$100**).
    // Relax these CJK/fullwidth/symbol boundaries while leaving pairing, nested
    // formatting, code, escapes, and ASCII math expressions to markdown-it.
    parser.inline.ruler.before('emphasis', 'chinese_strong', (state, silent) => {
      if (silent || state.src.charCodeAt(state.pos) !== 0x2A) return false;
      const scanned = state.scanDelims(state.pos, true);
      const before = charBefore(state.src, state.pos);
      const after = charAfter(state.src, state.pos + scanned.length, state.posMax);
      const opens = !scanned.can_open
        && isWordChar(before)
        && (isNonAsciiPunct(after) || (scanned.length >= 2 && CJK_TEXT_RE.test(before) && isMdPunct(after)));
      const closes = !scanned.can_close
        && isWordChar(after)
        && (
          isNonAsciiPunct(before)
          || (scanned.length >= 2 && isMdPunct(before) && (CJK_TEXT_RE.test(after) || before === ':'))
        );
      if (!opens && !closes) return false;

      for (let index = 0; index < scanned.length; index += 1) {
        const token = state.push('text', '', 0);
        token.content = '*';
        state.delimiters.push({
          marker: 0x2A,
          length: scanned.length,
          token: state.tokens.length - 1,
          end: -1,
          open: scanned.can_open || opens,
          close: scanned.can_close || closes,
        });
      }
      state.pos += scanned.length;
      return true;
    });

    const defaultLinkOpen = parser.renderer.rules.link_open
      || ((tokens, index, options, env, renderer) => renderer.renderToken(tokens, index, options));
    parser.renderer.rules.link_open = (tokens, index, options, env, renderer) => {
      tokens[index].attrSet('rel', 'noopener noreferrer');
      return defaultLinkOpen(tokens, index, options, env, renderer);
    };
  }

  function render(value, options = {}) {
    const safeMarkdown = stripUnsafeLinks(stripMarkdownImages(String(value ?? '')));
    if (!parser) return `<p>${escapeHtml(safeMarkdown).replace(/\n/g, '<br>')}</p>`;
    return parser.render(safeMarkdown, options);
  }

  function splitUserBubbleParts(value) {
    const lines = String(value ?? '').replace(/\r\n?/g, '\n').split('\n');
    const parts = [];
    let buffer = [];
    let mode = '';
    let fenceChar = '';
    let fenceLength = 0;

    const flush = () => {
      const part = buffer.join('\n').trim();
      if (part) parts.push(part);
      buffer = [];
      mode = '';
    };
    const lineMode = trimmed => {
      if (/^(?:[-*+]\s+|\d+[.)]\s+)/.test(trimmed)) return 'list';
      if (/^>\s?/.test(trimmed)) return 'quote';
      if (/^\|/.test(trimmed)) return 'table';
      return 'plain';
    };

    for (let index = 0; index < lines.length; index += 1) {
      const line = lines[index].trimEnd();
      const trimmed = line.trim();

      if (mode === 'fence') {
        buffer.push(line);
        const closing = trimmed.match(/^(`+|~+)\s*$/);
        if (closing && closing[1][0] === fenceChar && closing[1].length >= fenceLength) flush();
        continue;
      }

      const opening = trimmed.match(/^(`{3,}|~{3,})/);
      if (opening) {
        flush();
        mode = 'fence';
        fenceChar = opening[1][0];
        fenceLength = opening[1].length;
        buffer.push(line);
        continue;
      }

      if (!trimmed) {
        const nextTrimmed = String(lines[index + 1] ?? '').trim();
        if (mode && mode !== 'plain' && lineMode(nextTrimmed) === mode) {
          buffer.push('');
        } else {
          flush();
        }
        continue;
      }

      if (/^#{1,6}\s+/.test(trimmed)) {
        flush();
        parts.push(trimmed);
        continue;
      }

      const nextMode = lineMode(trimmed);
      if (nextMode !== 'plain' || (mode === 'list' && /^\s{2,}\S/.test(line))) {
        const structuredMode = nextMode === 'plain' ? mode : nextMode;
        if (mode && mode !== structuredMode) flush();
        mode = structuredMode;
        buffer.push(line);
        continue;
      }

      flush();
      parts.push(trimmed);
    }

    flush();
    return parts;
  }

  return { escapeHtml, render, splitUserBubbleParts };
});
