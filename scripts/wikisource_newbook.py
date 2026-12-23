#!/usr/bin/env python3
"""新書發佈：分頁稿（proof/NNN.md）→ 索引頁、逐張 Page:、主頁、回讀核對。

用法：wikisource_newbook.py 工作目錄 步驟
步驟：check（本機轉換）、mock（唔登入試拼）、upload、index、pages [起 迄]、extra、preview、main、verify。
book.json 欄位同先後見 references/metadata-and-api.md〈新書逐頁發佈〉。

book.json: {id, file, first, last, title, header{...}, license, categories[], index{...},
            skip:[頁], images:{"images/scan-007.png": "File 名"}, thumb_page, volumes[], parts[]}
"""
import sys, re, json, html, time, hashlib, datetime, difflib, os
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parent))
from publisher.main_layout import explain, layout_problems  # noqa: E402
CRED = os.environ.get('WS_CRED', '~/.config/wikisource-publish/credentials.json')  # 獲批後用 WS_CRED 指去機械人帳號嘅憑證檔
CONT = '@@CONT@@'
GAP = int(os.environ.get('WS_GAP', '62'))  # 未有機械人權限，自動寫入每次相隔 60 秒以上
SUMMARY = 'AI 輔助辨識及對圖校對（Claude Opus），未經人手校對'
TAGS = r'table|tr|td|th|br|sup|sub|u|small|ruby|rt|rb|caption'


def clients():
    from publisher.models import clients as mk
    c, w = mk(CRED); c.login(); w.login(); return c, w


ACCT = {}


def save(w, title, text, summary, **k):
    """所有寫入都經呢度：同舊書工具共用全機鎖，亦計埋同一帳號其他程式同人手嘅編輯。有機械人權限先加快。"""
    from publisher.pages_workflow import paced, wait_for_account, _identity
    if not ACCT: ACCT['name'], ACCT['bot'] = _identity(w)
    gap = int(os.environ.get('WS_FAST', '6')) if ACCT['bot'] else max(GAP, 62)
    with paced(ACCT['name'], gap):
        wait_for_account(w, ACCT['name'], gap, tries=10); return w.edit(title, text, summary, bot=ACCT['bot'], **k)


def load(work):
    work = Path(work); b = json.loads((work / 'book.json').read_text()); b['work'] = work; return b


def loc(b, n):
    """全書頁次 → (共享資源檔名, 檔內頁次)。book.json `volumes`: [{file,first,last,index}]，冇就係單檔。"""
    for v in b.get('volumes', []):
        if v['first'] <= n <= v['last']: return v['file'], n - v['first'] + 1
    return b['file'], n


def pages(b):
    out = []
    order = [n for n in range(b['first'], b['last'] + 1) if n not in b.get('skip', [])]  # skip：有著作權等原因唔收嘅頁
    b['start'] = b['last'] if b.get('reversed') else b['first']
    for n in (reversed(order) if b.get('reversed') else order):
        t = (b['work'] / f'proof/{n:03d}.md').read_text(encoding='utf-8').strip('\n')
        cont = t.startswith(CONT)
        if cont: t = t[len(CONT):].lstrip('\n')
        assert CONT not in t, n
        out.append((n, cont, t))
    return out


def esc(s):
    """正文行轉 wikitext；只放行少量 HTML 標籤。"""
    s = re.sub(r'\\([\\*_`\[\]#<>])', lambda m: '\0%d\0' % ord(m[1]), s)
    parts = re.split(rf'(</?(?:{TAGS})\b[^<>]*>)', s)
    for i in range(0, len(parts), 2):
        x = parts[i].replace('&', '&amp;') if re.search(r'&#?\w+;', parts[i]) else parts[i]
        x = x.replace('<', '&lt;').replace('>', '&gt;')
        x = re.sub(r'\*\*(.+?)\*\*', r"'''\1'''", x)
        for a in ('[[', ']]', '{{', '}}', '~~~', '__'):
            x = x.replace(a, '<nowiki>' + a + '</nowiki>')
        parts[i] = x
    s = ''.join(parts)
    s = re.sub('\0(\\d+)\0', lambda m: {'<': '&lt;', '>': '&gt;'}.get(chr(int(m[1])), chr(int(m[1]))), s)
    if re.match(r'[*#:;= ]|-{4}|\{\||\|', s): s = '<nowiki>' + s[0] + '</nowiki>' + s[1:]
    return s


def to_wiki(n, cont, t, b):
    if not t.strip(): return ''
    out = []
    for blk in re.split(r'\n\s*\n', t):
        blk = blk.strip('\n')
        if not blk.strip(): continue
        m = re.match(r'(#{1,6})\s+(.*)$', blk)
        if m and '\n' not in blk:
            k = len(m[1]); x = esc(m[2].strip())
            out.append('{{center|{{x-larger|' + x + '}}}}' if k == 1 else '=' * k + ' ' + x + ' ' + '=' * k); continue
        m = re.match(r'(.+?)…{2,}([^…]+)$', blk) if n in b.get('dotted_toc', []) and '\n' not in blk else None
        if m:
            out.append('{{Dotted TOC page listing|entrytext=' + esc(m[1].strip()) + '|pagetext=' + esc(m[2].strip()) + '|symbol=……|spaces=0|col3-width=4em|hi=1em}}'); continue
        m = re.match(r'!\[(.*?)\]\((.*?)\)$', blk)
        if m:
            f = b.get('images', {}).get(m[2])
            if not f: raise SystemExit(f'第 {n} 頁：圖 {m[2]} 未有檔名')
            if isinstance(f, dict):  # 由掃描頁裁圖：page、box（原圖像素）、size（全頁闊高）、width（顯示闊度）
                x0, y0, x1, y1 = f['box']; k = f['width'] / (x1 - x0)
                out.append('{{CSS image crop|Image=%s|Page=%d|' % loc(b, f['page']) + f'bSize={round(f["size"][0] * k)}|cWidth={f["width"]}|cHeight={round((y1 - y0) * k)}|oTop={round(y0 * k)}|oLeft={round(x0 * k)}|Location=center|Alt={esc(m[1])}' + '}}'); continue
            out.append(a_ := f'[[File:{f}|frameless|center|{b.get("imgwidth", 500)}px|{esc(m[1])}]]'); continue
        if blk.startswith('<table'):
            x = re.sub(r'\s*\n\s*', '', blk)
            x = re.sub(r'<table[^>]*>', '<table class="wikitable">', x)
            out.append(esc(x)); continue
        out.append('<br />'.join(esc(l.rstrip()) for l in blk.split('\n')))
    body = '\n\n'.join(out)
    return body


def page_text(body, level, user, head='', foot=''):
    return f'<noinclude><pagequality level="{level}" user="{user}" />{head}</noinclude>{body}<noinclude>{foot}</noinclude>'


def full_page(n, cont, t, b, user):
    """整張 Page: 原始碼。book.json `join_tables` 列出「表接去下一張」嘅頁次：前頁唔閂表、後頁唔開表，開閂標籤放喺 noinclude，嵌入主頁就係一個完整嘅表。"""
    J = set(b.get('join_tables', [])); opened, left = n - 1 in J, n in J
    body = to_wiki(n, cont or opened, t, b); T = '<table class="wikitable">'; seq = [x for x in pages(b) if x[2].strip()]
    nx = next((seq[i + 1] for i, x in enumerate(seq[:-1]) if x[0] == n), None)
    # 分段標記放喺上一頁頁尾：<pages> 會喺頁間插入空格同頁碼，放喺頁首會多一行空白。標題要喺行首，所以標題開頭嘅頁先換行。
    if body.startswith('==') and (n != b['start'] or b.get('lead_newline')):  # 全書第一張就係標題嘅，設 lead_newline
        body = '\n' + body
    if body and not left and nx and (body.rsplit('\n', 1)[-1].startswith('==') or not nx[1] and not nx[2].lstrip().startswith('##')): body += '\n\n{{nop}}'
    if opened: assert body.startswith(T), n; body = body[len(T):]
    if left: assert body.endswith('</table>'), n; body = body[:-len('</table>')]
    lv = 0 if not body else 2 if n in b.get('problem_pages', []) else 1  # 2＝有問題（掃描損毀等）
    return page_text(body, lv, user, '\n' + T if opened else '', '</table>' if left else ''), lv


def whole(b, total=None):
    """館藏正文：頁標落喺頁界，跨頁直接接落。"""
    s = ''; J = set(b.get('join_tables', []))
    for n, cont, t in pages(b):
        mk = f'<!-- scan {n} -->'
        if not s: s = mk + '\n' + t if t else mk; continue
        if n - 1 in J:
            assert s.endswith('</table>') and t.startswith('<table>'), n; h = s[:-len('</table>')].rstrip('\n'); m = re.search(r'</t[dh]></tr>$', h); assert m, n; s = h[:m.start()] + mk + m[0] + '\n' + t[len('<table>'):].lstrip('\n'); continue  # 頁標放喺上頁最後一格入面
        if not t: s += mk
        elif cont: s += mk + t
        else: s += mk + '\n\n' + t
    return s + '\n'


def plain(x):
    x = re.sub(r'<!--.*?-->', '', x, flags=re.S)
    x = re.sub(r'!\[(.*?)\]\(.*?\)', '', x)
    x = re.sub(r'(?m)^#{1,6}\s+', '', x).replace('**', '')
    x = re.sub(r'\\([\\*_`\[\]#<>])', r'\1', x)
    x = re.sub(rf'</?(?:{TAGS})\b[^<>]*>', '', x)
    return re.sub('…{2,}', '……', re.sub(r'\s|\u200b|\ufeff', '', html.unescape(x)))


def rendered(h):
    h = re.sub(r'(?s)<(style|script)\b.*?</\1>', '', h)
    h = re.sub(r'(?s)<span class="mw-editsection".*?</span>\s*</span>|<span class="mw-editsection">.*?\]</span></span>', '', h)
    h = re.sub(r'<[^>]+>', '', h)
    return re.sub('…{2,}', '……', re.sub(r'\s|\u200b|\ufeff', '', html.unescape(h)))


def diff(a, b_, k=8):
    r = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b_, autojunk=False).get_opcodes():
        if op != 'equal': r.append((op, a[max(0, i1 - 8):i2 + 8], b_[max(0, j1 - 8):j2 + 8]))
    return r[:k]


def cmd_check(b):
    P = pages(b); bad = []; prev = ''
    for n, cont, t in P:
        w = full_page(n, cont, t, b, 'X')[0]
        (b['work'] / 'wiki').mkdir(exist_ok=True); (b['work'] / f'wiki/{n:03d}.wiki').write_text(w)
        if re.search(r'[A-Za-z]:\\|/home/', t): bad.append((n, '路徑'))
        if cont and (n == b['start'] or not prev): bad.append((n, '接續但上頁空'))
        prev = t
        if re.search(r'(?m)^[-*] |^\d+\. ', t): bad.append((n, '清單符號'))
    txt = whole(b)
    cnt = {k: txt.count(k) for k in '教敎卽即衛衞爲為眞真旣既內内戶户値值敍敘決决'}
    print('頁', len(P), '字', len(plain(txt)), '□', txt.count('□'), '空頁', [n for n, c, t in P if not t.strip()], '接續', sum(c for _, c, _ in P))
    print('字形', cnt); print('問題', bad)


def cmd_pages(b, a=None, z=None):
    c, w = clients(); user = w.request({'action': 'query', 'meta': 'userinfo'})['query']['userinfo']['name']
    st = b['work'] / 'pages-state.json'; S = json.loads(st.read_text()) if st.exists() else {}
    talk = w.page('User talk:' + user)['revid']; k = 0
    for n, cont, t in pages(b):
        if a and not int(a) <= n <= int(z): continue
        text, lv = full_page(n, cont, t, b, user)
        title = 'Page:%s/%d' % loc(b, n); h = hashlib.sha256(text.encode()).hexdigest()
        if S.get(str(n), {}).get('sha256') == h: continue
        if k and k % 10 == 0 and w.page('User talk:' + user)['revid'] != talk: raise SystemExit(f'討論頁有新留言，喺第 {n} 張之前停低，請人睇過先繼續')
        cur = w.page(title)
        if cur['missing']: r = save(w, title, text, SUMMARY if lv else '空白頁', create_only=True)
        elif str(n) in S and cur['revid'] == S[str(n)]['revid']: r = save(w, title, text, '調整分段或對照掃描修正（Claude Opus 輔助），未經人手校對', base_revision=cur['revid'])
        elif cur['content'].rstrip('\n') == text: r = {'status': 'noop', 'revid': cur['revid']}
        else: print('略過，已有他人內容', n); continue
        S[str(n)] = {'revid': r['revid'], 'sha256': h, 'level': lv, 'status': r['status']}
        st.write_text(json.dumps(S, ensure_ascii=False, indent=1)); print(n, r['status'], r['revid'], flush=True); k += 1


def index_text(b):
    i = b['index']; f = ['Type', 'Title', 'Volume', 'Language', 'Author', 'Translator', 'Editor', 'Illustrator', 'Year', 'Publisher', 'Address', 'Key', 'Source', 'Image', 'Progress', 'Volumes', 'Pages', 'Remarks', 'Width', 'Css']
    d = {'Type': 'book', 'Language': 'zh-hant', 'Source': 'pdf', 'Image': '1', 'Progress': 'C', **i}
    return '{{:MediaWiki:Proofreadpage_index_template\n' + ''.join(f'|{k}={d.get(k, "")}\n' for k in f) + '}}' + ''.join(f'\n[[Category:{c}]]' for c in b.get('index_categories', []))


def cmd_upload(b):
    """上載原件去共享資源；同 SHA-1 檔會重用，同名異檔會拒絕。"""
    c, w = clients(); u = b['upload']
    d = '=={{int:filedesc}}==\n{{Information\n|description={{zh|1=' + u['description'] + '}}\n|date=' + u['date'] + '\n|source=' + u['source'] + '\n|author=' + u['author'] + '\n|permission=\n|other versions=\n}}\n\n=={{int:license-header}}==\n' + u['license'] + '\n' + ''.join(f'\n[[Category:{x}]]' for x in u.get('categories', [])) + '\n'
    r = c.upload(b['work'] / 'src.pdf', b['file'], d, '上載原書掃描'); (b['work'] / 'upload.json').write_text(json.dumps(r, ensure_ascii=False, indent=1, default=str)); print(json.dumps(r, ensure_ascii=False, default=str)[:600])


def cmd_index(b):
    if b.get('volumes') and not b.get('_v'):
        for v in b['volumes']: cmd_index({**b, 'file': v['file'], 'index': {**b['index'], **v['index']}, '_v': 1})
        return
    c, w = clients(); title = 'Index:' + b['file']; cur = w.page(title); text = index_text(b)
    if cur['missing']: r = save(w, title, text, '建立校對索引', create_only=True)
    else:
        print('現有：\n', cur['content']); r = save(w, title, text, '補書目資料同頁碼對照', base_revision=cur['revid'])
    print(r)


def cmd_extra(b):
    """建作者頁、作者分類等附屬頁；已有就唔郁。"""
    c, w = clients()
    for x in b['extra_pages']:
        cur = w.page(x['title'])
        if not cur['missing']: print('已有', x['title']); continue
        print(x['title'], save(w, x['title'], x['text'], x['summary'], create_only=True))


def aux_toc(b):
    """主頁目錄：<pages> 入面嘅標題唔會自動入目錄，所以由程式列頭兩級（太多就只列第一級），重名標題用 _2、_3 錨點。"""
    H = []; seen = {}
    for n, cont, t in pages(b):
        for m in re.finditer(r'(?m)^(#{2,6})\s+(.*)$', t):
            x = re.sub(r'\\([\\*_`\[\]#<>])', r'\1', m[2].strip()); k = re.sub(r'\s+', '_', x); seen[k] = seen.get(k, 0) + 1
            H.append((len(m[1]), x, k + (f'_{seen[k]}' if seen[k] > 1 else '')))
    top = [h for h in H if h[0] <= 3]; top = top if len(top) <= b.get('toc_max', 90) else [h for h in H if h[0] == 2]
    if len(top) < 3: return ''
    f = lambda x: re.sub(r'[\[\]{}|<>]', lambda m: f'&#{ord(m[0])};', x)
    return '{{Auxiliary Table of Contents/s|style=display:flow-root}}\n' + ''.join('*' * (h[0] - 1) + f' [[#{f(h[2])}|{f(h[1])}]]\n' for h in top) + '{{Auxiliary Table of Contents/e}}\n\n'


def parts(b):
    """大書分頁：book.json `parts`: [{title,section,first,last}]，第一個係根頁（title 同全書）。每部分當一本細書處理；冇設就係單頁。"""
    if not b.get('parts') or b.get('_p') is not None: return [b]
    out = []; P = b['parts']
    for i, p in enumerate(P):
        h = dict(b['header'])
        if i:
            h.update(section=p['section'], notes=p.get('notes', ''), previous=f"[[{P[i - 1]['title']}|{P[i - 1].get('short', P[i - 1]['section'])}]]" if i > 1 else f"[[{P[0]['title']}|{P[0]['section']}]]", next=f"[[{P[i + 1]['title']}|{P[i + 1].get('short', P[i + 1]['section'])}]]" if i + 1 < len(P) else '')
        else: h.update(next=f"[[{P[1]['title']}|{P[1].get('short', P[1]['section'])}]]")
        out.append({**b, '_p': i, '_whole': b, 'title': p['title'], 'header': h, 'first': p['first'], 'last': p['last'], 'ranges': p.get('ranges') or vol_ranges(b, p['first'], p['last']), 'license': b['license'] if not i else '', 'categories': b['categories'] if not i else []})
    return out


def vol_ranges(b, a, z):
    return [[max(a, v['first']), min(z, v['last'])] for v in b.get('volumes', []) if v['first'] <= z and v['last'] >= a] or [[a, z]]


def parts_toc(b):
    P = b['parts'][1:]
    return '== 目錄 ==\n' + ''.join(('' if not p.get('group') else f"; {p['group']}\n") + f"* [[{p['title']}|{p.get('toc', p['section'])}]]\n" for p in P) + '\n'


MODULE_MAX = 240  # {{transclude pages}} 每張用兩次「高開銷函數」，一頁上限 500 次


def embed_mode(b, rng):
    """<pages> 入面嘅標題唔會登記做章節，左邊欄目錄會係空，所以唔用佢。預設 {{transclude pages}}；太多張就直接嵌入 {{Page:}}，自己補頁碼錨點。"""
    dotted = any(re.search(r'\{\{Dotted TOC|(?m:^(\{\||[*#:;]))', full_page(n, c, x, b.get('_whole', b), 'X')[0]) for n, c, x in pages(b))  # 嗰個模板會將單個換行合併，點線目次、wiki 表格同清單會散
    return b.get('embed') or ('module' if not dotted and sum(abs(y - x) + 1 for _, x, y in rng) <= MODULE_MAX else 'direct')


def direct_embed(b, rng0):
    P = {n: (cont, t) for n, cont, t in pages(b)}; out = ''
    for a, z in rng0:
        for n in range(a, z + 1):
            f_, k = loc(b, n)[:2]; cont, t = P.get(n, (False, ''))
            s = '<span>{{:MediaWiki:Proofreadpage_pagenum_template|page=Page:' + f'{f_}/{k}|num={n}' + '}}</span>'  # 同 <pages> 一樣嘅頁碼標記
            out += ('' if cont or not out else '\n') + s + ('' if cont or not re.match(r'\s*(#{2,6} |<table|\||!\[)', t) else '\n') + '{{Page:' + f'{f_}/{k}' + '}}'
    return out


def scan_thumb(b, rng):
    n = b.get('thumb_page'); f_, k = loc(b, n)[:2] if n else rng[0][:2]
    if b.get('reversed') and not n: k = rng[0][2]
    return f"[[File:{f_}|{'page=%d|' % k if k > 1 else ''}thumb|{b.get('thumb_caption', b['header']['title'] + '原文掃描')}]]\n\n"


def scan_links(s):
    """頁首嘅「底本見[[Index:X]]」改做連去原書掃描同逐頁校對本，唔顯示檔名。"""
    def f(m):
        F = re.findall(r'\[\[Index:([^\]|]+)\]\]', m[1]); k = lambda i: '' if len(F) == 1 else '（' + '一二三四五六七八九十'[i] + '）'
        return '底本見' + '、'.join(f'[[:File:{x}|原書掃描{k(i)}]]' for i, x in enumerate(F)) + '，逐頁校對見' + '、'.join(f'[[Index:{x}|索引頁{k(i)}]]' for i, x in enumerate(F))
    return re.sub(r'底本見((?:\[\[Index:[^\]|]+\]\]、?)+)', f, s)


def main_text(b):
    H = {k: scan_links(v) if k == 'notes' else v for k, v in b['header'].items()}
    rng0 = b.get('ranges') or [[v['first'], v['last']] for v in b.get('volumes', [])] or [[b['first'], b['last']]]
    rng = [(loc(b, x)[0], loc(b, x)[1], loc(b, y)[1]) for x, y in rng0]; e = embed_mode(b, rng)
    h = '{{' + b.get('header_template', 'header') + '\n' + ''.join(f' | {k} = {v}\n' for k, v in H.items()) + '}}\n{{robot made}}\n\n' + scan_thumb(b, rng) + (parts_toc(b) if b.get('_p') == 0 else '')
    if e == 'pages': body = '\n\n'.join(f'<pages index="{f_}" from="{x}" to="{y}" />' for f_, x, y in rng)
    elif e == 'direct': body = direct_embed(b, rng0)
    else: body = '\n\n'.join('{{transclude pages|' + f_ + f'|{x}|{y}' + (('|reversed=yes') if b.get('reversed') else '') + '}}' for f_, x, y in rng)
    return h + body + '\n\n' + b['license'] + '\n' + ''.join(f'\n[[Category:{c}]]' for c in b['categories'])


def toc_check(w, b, text=None):
    """左邊欄目錄有冇齊：返回（登記章節數，正文標題數）。"""
    a = {'action': 'parse', 'prop': 'sections', 'title': b['title'], 'text': text, 'contentmodel': 'wikitext'} if text is not None else {'action': 'parse', 'prop': 'sections', 'page': b['title']}
    s = w.request(a, post=True)['parse']['sections']; H = sum(len(re.findall(r'(?m)^#{2,6} ', t)) for _, _, t in pages(b)) + (b.get('_p') == 0)
    return len(s), H


def cmd_main(b):
    if b.get('parts') and b.get('_p') is None:
        Q = parts(b)
        for x in Q[1:] + Q[:1]: cmd_main(x)  # 先子頁後根頁
        return
    text = main_text(b); bad = layout_problems(text)
    if bad: raise SystemExit('版面唔合規，唔寫入：\n' + explain(bad))
    c, w = clients(); cur = w.page(b['title']); ms = b['work'] / (f'main-state-{b["_p"]}.json' if b.get('_p') is not None else 'main-state.json')
    if not cur['missing'] and cur['content'].rstrip('\n') == text.rstrip('\n'): print('已係最新', b['title'], cur['revid']); return
    if cur['missing']: r = save(w, b['title'], text, '以校對頁嵌入全書；AI 輔助辨識及對圖校對（Claude Opus），待人手複查', create_only=True)
    elif ms.exists() and json.loads(ms.read_text())['revid'] == cur['revid']: r = save(w, b['title'], text, '改用左欄目錄，加原書掃描縮圖', base_revision=cur['revid'])
    else: raise SystemExit('同名頁已存在：' + str(cur['revid']))
    ms.write_text(json.dumps(r, ensure_ascii=False, indent=1)); print(r)


def cmd_preview(b):
    """唔寫入：用 action=parse 比較兩種嵌入法同稿件純文字。"""
    if b.get('parts') and b.get('_p') is None:
        for x in parts(b): print('——', x['title']); cmd_preview(x)
        return
    c, w = clients(); want = plain(whole(b)); x = main_text(b)
    h = w.parse(x, b['title'])['html']; got = rendered(h); k = got.find(want[:20]); seg = got[k:k + len(want)] if k >= 0 else ''
    cnt = lambda z: [len(re.findall(f'<{g}[ >]', z)) for g in ('table', 'tr', 't[dh]', 'li', 'p')]
    st, st0 = cnt(h), cnt(w.parse(main_text({**b, 'embed': 'pages'}), b['title'])['html'])  # 同官方 <pages> 比表、行、格、清單、段落
    print('結構', st, '對照', st0, '' if st[:4] == st0[:4] else '唔同')
    s, n = toc_check(w, b, x); ok = st[:4] == st0[:4] and want in got and s == n and '函数调用' not in h and 'function calls' not in h
    raw = html.unescape(re.sub(r'<[^>]+>', '', h)); joint = len(re.findall(r'[\u4e00-\u9fff] [\u4e00-\u9fff]', raw))
    bad = layout_problems(x, s, n); ok = ok and not bad
    if bad: print('版面唔合規：\n' + explain(bad))
    print('module', '全文相符', ok, '左欄目錄', s, '應有', n, '嵌入法', re.search(r'transclude pages|<pages|\{\{Page:', x)[0], '漢字間半形空格', joint, '標題', len(re.findall(r'<h[2-6]', h)), '表', h.count('<table'))
    if want not in got: print(diff(want, seg))


def cmd_mock(b):
    """唔登入、唔寫入：模仿 <pages> 將各頁串埋去解析，核段落、標題、表同全文。"""
    import urllib.request, urllib.parse
    P = pages(b); x = ''
    for n, cont, t in P: x += f'&#32;<span><span class="pagenum ws-pagenum" id="{n}"></span></span>' + re.sub(r'(?s)<noinclude>.*?</noinclude>', '', full_page(n, cont, t, b.get('_whole', b), 'X')[0])
    q = urllib.parse.urlencode({'action': 'parse', 'format': 'json', 'formatversion': 2, 'contentmodel': 'wikitext', 'text': x, 'title': '沙盒', 'disablelimitreport': 1, 'prop': 'text', 'disableeditsection': 1, 'disabletoc': 1}).encode()
    h = json.load(urllib.request.urlopen(urllib.request.Request('https://zh.wikisource.org/w/api.php', q, {'User-Agent': 'wikisource-proofread/1.0'}), timeout=120))['parse']['text']; (b['work'] / 'mock.html').write_text(h)
    J = b.get('join_tables', []); want = plain(whole(b)); got = rendered(h)
    print({'全文相符': want in got, '多餘空行': len(re.findall(r'<p>\s*<br ?/?>', h)), '標題': [len(re.findall(r'<h[2-6]', h)), sum(len(re.findall(r'(?m)^#{2,6} ', t)) for _, _, t in P)], '表': [h.count('<table'), sum(t.count('<table') for _, _, t in P) - len(J)], '未解析標題': len(re.findall(r'>\s*={2,6} ', h))})
    if want not in got: print(diff(want, got))


def layout_only_edit(expected, actual, editor, user):
    """其他編者改過嘅頁：字、標記逐個相同，只係空白同分行唔同，就保留人哋嘅修訂，唔當出錯。"""
    squeeze = lambda z: re.sub(r'\s+', '', z)
    return bool(editor) and editor != user and squeeze(expected) == squeeze(actual)


def cmd_verify(b):
    c, w = clients(); user = w.request({'action': 'query', 'meta': 'userinfo'})['query']['userinfo']['name']; P = pages(b); bad = []; rev = {}; kept = []
    name = {'Page:%s/%d' % loc(b, n): n for n, _, _ in P}
    for i in range(0, len(P), 40):
        q = w.request({'action': 'query', 'titles': '|'.join('Page:%s/%d' % loc(b, n) for n, _, _ in P[i:i + 40]), 'prop': 'revisions', 'rvprop': 'content|ids|user', 'rvslots': 'main'}, post=True)
        for p in w._pages(q):
            n = name[p['title']]; rev[n] = None if 'missing' in p else (p['revisions'][0]['revid'], p['revisions'][0]['slots']['main'].get('content', p['revisions'][0]['slots']['main'].get('*')), p['revisions'][0].get('user'))
    for n, cont, t in P:
        exp = full_page(n, cont, t, b, user)[0]
        if not rev.get(n): bad.append((n, '未建'))
        elif rev[n][1].rstrip('\n') != exp:
            if layout_only_edit(exp, rev[n][1], rev[n][2], user): kept.append({'page': n, 'revision': rev[n][0]})
            else: bad.append((n, '內容唔同' if rev[n][2] == user else '其他編者改過內容，要對圖核實，唔好覆蓋'))
    R = []
    for x in parts(b):
        d = w.request({'action': 'parse', 'page': x['title'], 'prop': 'text|revid|categories|links|images', 'disableeditsection': 1, 'disabletoc': 1, 'variant': 'zh'})['parse']
        h = d['text'] if isinstance(d['text'], str) else d['text']['*']
        got = rendered(h); want = plain(whole(x)); k = got.find(want[:20]); body = got[k:k + len(want)] if k >= 0 else got; eq = want in got
        s, n = toc_check(w, x)
        lay = layout_problems(w.page(x['title'])['content'], s, n)
        R.append({'title': x['title'], 'layout_problems': lay, 'toc_sections': [s, n], 'revision': d['revid'], 'text_equal': eq, 'characters': len(want), 'diff': [] if eq else diff(want, body), 'tables': h.count('<table'), 'red_links': [l['title'] for l in d['links'] if not l.get('exists', 'exists' in l) and not l['title'].startswith('File:')], 'categories': [y.get('category', y.get('*')) for y in d['categories']]})
    r0 = R[0]
    rep = {'checked_utc': datetime.datetime.now(datetime.timezone.utc).isoformat(), 'title': b['title'], 'revision': r0['revision'], 'pages': len(P), 'page_problems': bad, 'layout_edits_by_others': kept, 'toc_sections': [y['toc_sections'] for y in R], 'layout_problems': sorted({z for y in R for z in y['layout_problems']}), 'text_equal': all(y['text_equal'] and not y['layout_problems'] for y in R), 'characters': sum(y['characters'] for y in R), 'diff': [z for y in R for z in y['diff']], 'tables': sum(y['tables'] for y in R), 'red_links': sorted({z for y in R for z in y['red_links']}), 'categories': r0['categories'], 'page_revisions': {n: v[0] for n, v in rev.items() if v}}
    if len(R) > 1: rep['subpages'] = R[1:]
    (b['work'] / 'main.wiki').write_text(w.page(b['title'])['content'])
    com = {}
    for f_ in [v['file'] for v in b.get('volumes', [])] or [b['file']]:
        i = w._pages(c.request({'action': 'query', 'titles': 'File:' + f_, 'prop': 'imageinfo|revisions', 'iiprop': 'size|sha1', 'rvprop': 'ids'}))[0]
        com[f_] = {'sha1': i['imageinfo'][0]['sha1'], 'size': i['imageinfo'][0]['size'], 'pages': i['imageinfo'][0].get('pagecount'), 'revision': i['revisions'][0]['revid']}
    (b['work'] / 'commons.json').write_text(json.dumps(com if b.get('volumes') else com[b['file']], ensure_ascii=False))
    (b['work'] / 'verify.json').write_text(json.dumps(rep, ensure_ascii=False, indent=1)); print(json.dumps({k: v for k, v in rep.items() if k != 'page_revisions'}, ensure_ascii=False, indent=1))


def cmd_apply(b, *files):
    """套用覆核員 find/replace；find 必須全頁唯一。"""
    log = []; n_ok = 0
    for f in files:
        for ln in Path(f).read_text().splitlines():
            if not ln.strip(): continue
            r = json.loads(ln)
            if 'replace' not in r or 'find' not in r: continue
            p = b['work'] / f'proof/{r["page"]:03d}.md'; t = p.read_text(); c = t.count(r['find'])
            if c != 1 or r['find'] == r['replace']: log.append((r['page'], c, r['find'][:40])); continue
            p.write_text(t.replace(r['find'], r['replace'])); n_ok += 1
    print('套用', n_ok, '未套用', log)


if __name__ == '__main__':
    if len(sys.argv) < 3 or 'cmd_' + sys.argv[2] not in globals(): raise SystemExit(__doc__)
    b = load(sys.argv[1]); globals()['cmd_' + sys.argv[2]](b, *sys.argv[3:])
