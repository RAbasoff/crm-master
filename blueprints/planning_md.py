# -*- coding: utf-8 -*-
"""md2html — компактный конвертер Markdown → HTML для страницы помощи.

Нужен только для одного: отрисовать docs/PLANNER_MANUAL_<lang>.md внутри
программы, чтобы инструкция была на трёх языках и всегда совпадала с
файлом-первоисточником. Внешних библиотек нет (Markdown не установлен),
поэтому разбираем сами: заголовки, таблицы, списки, цитаты, код, жирный.
"""
import html
import re


def md2html(text):
    """Markdown → HTML. Специально под структуру наших руководств."""
    out = []
    lines = text.replace('\r\n', '\n').split('\n')
    i = 0
    in_table = False
    in_code = False
    in_ul = False
    in_ol = False
    para = []

    def flush_para():
        nonlocal para
        if para:
            out.append('<p>%s</p>' % inline(' '.join(para)))
            para = []

    def close_lists():
        nonlocal in_ul, in_ol
        if in_ul:
            out.append('</ul>')
            in_ul = False
        if in_ol:
            out.append('</ol>')
            in_ol = False

    def close_table():
        nonlocal in_table
        if in_table:
            out.append('</tbody></table></div>')
            in_table = False

    def inline(s):
        s = html.escape(s, quote=False)
        s = re.sub(r'\*\*(.+?)\*\*', r'<strong>\1</strong>', s)
        s = re.sub(r'`([^`]+)`', r'<code>\1</code>', s)
        s = re.sub(r'\*([^*]+)\*', r'<em>\1</em>', s)
        return s

    while i < len(lines):
        ln = lines[i]
        s = ln.strip()

        # fenced code
        if s.startswith('```'):
            flush_para(); close_lists(); close_table()
            if in_code:
                out.append('</code></pre>')
                in_code = False
            else:
                out.append('<pre><code>')
                in_code = True
            i += 1
            continue
        if in_code:
            out.append(html.escape(ln) + '\n')
            i += 1
            continue

        # horizontal rule
        if s in ('---', '***', '___') and i > 0:
            flush_para(); close_lists(); close_table()
            out.append('<hr>')
            i += 1
            continue

        # headings
        m = re.match(r'^(#{1,4})\s+(.*)$', s)
        if m:
            flush_para(); close_lists(); close_table()
            lvl = len(m.group(1))
            out.append('<h%d>%s</h%d>' % (lvl, inline(m.group(2)), lvl))
            i += 1
            continue

        # blockquote
        if s.startswith('>'):
            flush_para(); close_lists(); close_table()
            buf = []
            while i < len(lines) and lines[i].strip().startswith('>'):
                buf.append(lines[i].strip().lstrip('>').strip())
                i += 1
            out.append('<blockquote>%s</blockquote>'
                       % inline(' '.join(x for x in buf if x)))
            continue

        # table
        if s.startswith('|') and s.endswith('|'):
            flush_para(); close_lists()
            cells = [c.strip() for c in s.strip('|').split('|')]
            if not in_table:
                out.append('<div class="mtable"><table>')
                out.append('<thead><tr>%s</tr></thead><tbody>'
                           % ''.join('<th>%s</th>' % inline(c) for c in cells))
                in_table = True
            elif set(''.join(cells)) <= set('-: '):
                pass  # separator row
            else:
                out.append('<tr>%s</tr>'
                           % ''.join('<td>%s</td>' % inline(c) for c in cells))
            i += 1
            continue

        # lists
        m = re.match(r'^(\s*)[-*+]\s+(.*)$', ln)
        if m:
            flush_para(); close_table()
            if in_ol:
                out.append('</ol>'); in_ol = False
            if not in_ul:
                out.append('<ul>'); in_ul = True
            out.append('<li>%s</li>' % inline(m.group(2)))
            i += 1
            continue
        m = re.match(r'^(\s*)\d+\.\s+(.*)$', ln)
        if m:
            flush_para(); close_table()
            if in_ul:
                out.append('</ul>'); in_ul = False
            if not in_ol:
                out.append('<ol>'); in_ol = True
            out.append('<li>%s</li>' % inline(m.group(2)))
            i += 1
            continue

        # blank line
        if not s:
            flush_para(); close_lists(); close_table()
            i += 1
            continue

        # ordinary paragraph text
        close_table()
        para.append(s)
        i += 1

    flush_para(); close_lists(); close_table()
    if in_code:
        out.append('</code></pre>')
    return '\n'.join(out)
