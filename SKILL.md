---
name: wikisource-publish
description: 按原 PDF 逐頁核對完整校對稿，將全冊文字、圖片同表格發佈到中文維基文庫，拒絕選刊同漏頁。按篇幅與結構選擇單頁全文或實質根頁＋語義子頁，兼顧 SEO、GEO 與維基文庫體例；唔負責重新 OCR 或改寫正文。
---

# 維基文庫發佈

用戶提供一個 Markdown 同一個 PDF（本地檔案或 Commons 連結），將已校對文獻完整發佈到中文維基文庫。社群要求 AI 輔助轉錄嘅書逐張存入 `Page:` 再嵌入主頁，做法見[逐頁轉錄](#逐頁轉錄)；唔再將全書正文直接貼入主頁。原始 Markdown、PDF 同圖片不改動。

明確要求「發佈／上載」即授權該書必要嘅文字、PDF、圖片操作；資料齊備就完成，唔每一步再問確認。只叫預覽、轉格式或研究時，不作遠端寫入。遇到已有同名頁，先比對；更新已有頁面須在用戶授權範圍內。唔以正式頁面作隨意測試。

## 全冊收錄（先核對，後發佈）

**每個 PDF 以原件全部實體頁為範圍。唔可以選刊、節錄，亦唔可以改名、拆篇、另造短 PDF 或者臨時 Markdown 縮窄範圍。** 唔好因推測版權疑慮抽走原文。按實據填寫適用模板，遇到確實無法全刊嘅情況保留完整稿、交代原因，唔刊殘稿。唔好用舊 job、直接呼叫 edit 或另外寫上載腳本繞過檢查。

1. 先鎖定用戶原件同獨立全本校對稿。文獻庫用 `--library` 同 `--record` 由 `record_dir()` 定位主稿。原件未下載先取原件，Commons 重用同樣要用已比對嘅 PDF。未校完、仍係選錄或者頁界未定，先對圖補校，唔估頁數。原 PDF 本身殘缺就照錄全部現存內容，喺頁首如實標明原缺範圍，唔拼入異版。
2. 逐張對照 PDF 同底稿。封面、封底、題字、題名、遺像、序跋、凡例、目錄、正文、外文、附錄、廣告、刊記、勘誤、圖表同註腳全部收錄。可辨文字一律照原文轉錄，包括倒裝外文、廣告及圖表入面嘅字。原圖照附，唔可以淨貼圖代替可辨文字。確實辨唔清先標缺字、附相應原圖。純空白、館章、掃描商字樣同後加借書袋等另記，唔混入正文。毋須重新轉錄重複書眉同頁碼。
3. 代理按[全冊核對記錄格式](references/metadata-and-api.md#全冊核對記錄)寫 `review.json`。記錄每張實頁嘅核對依據，唔可以淨係按字數、頁標、自動分類或生成稿填寫。可沿用有原件、正文雜湊同核校範圍可追溯嘅逐頁實據，改過嘅地方另核。冇頁標嘅舊稿要先按圖補標。用 `audit` 比對後先 `prepare`。同一次分頁發佈共用一份完整稿及清單，全部頁預演通過先刊子頁，最後刊根頁。
4. 補刊先核對指定修訂同現版，按同一底本補漏，保留其他人嘅正確修訂。已有獨立文章、異版或逐頁轉錄要逐件核實，唔好將另一版本當成本版全文。新工作必須經全冊核對，舊工作檔只供查閱。
5. 最後比對**實際網上全文**同獨立底稿，逐一查齊分頁、原圖及圖表並做瀏覽器驗收。錄低前後修訂、原缺頁、疑字同各項證據。淨係 API 通過、PDF 連結存在、目錄齊、頁標齊、單篇相符，都唔可以標為整冊完成。

## 逐頁轉錄

AI 輔助轉錄嘅書，文字以 `Page:` 逐張頁面為準，主頁嵌入各張。逐頁一律標 1 級「未校對」，真正空白嘅張先標 0 級；主頁一律有 `{{robot made}}`，只由人工校對者移除。

### 主頁版面硬性要求

以下每項都係用戶或者管理員指正過嘅錯，工具寫入前自動核對（`publisher/main_layout.py`），唔合規就唔寫。唔好繞過，亦唔好人手改返舊做法。範本：[國賊孫文](https://zh.wikisource.org/wiki/國賊孫文)。

1. **目錄用左邊欄嘅 sticky 目錄**，由正文標題自動生成。唔准加 `{{Auxiliary Table of Contents}}` 綠色章節框，亦唔准自己砌章節清單。只有拆咗子頁嘅根頁可以有 `== 目錄 ==` 連去各子頁。
2. **唔准用 `<pages>`**：入面嘅標題唔會登記做章節，左邊欄會空晒。
3. **嵌入方法**：逐張 `{{Page:…}}` 直接嵌入一定得。`{{transclude pages}}` 只限冇 wiki 表格（`{|`）、清單同點線目次，而且唔過 240 張嘅書：佢會合併單個換行、整爛表格，太多張仲會出 Lua 錯誤。工具會自動揀，並同官方嵌入法對照表、行、格同清單數目。
4. **開頭右邊要有連去原 PDF 嘅縮圖**：`[[File:原檔.pdf|thumb|書名原文掃描]]`，擺喺 `{{robot made}}` 之後。封面唔喺第 1 張就用 `page=` 指返。
5. **頁首唔好顯示一長串檔名**：寫「底本見[[:File:X.pdf|原書掃描]]，逐頁校對見[[Index:X.pdf|索引頁]]」。
6. 寫完要用瀏覽器睇：左邊欄目錄有晒章節、捲頁會跟住郁，縮圖載入到，撳落去係原書掃描。淨係 API 通過唔算完成。

`preview` 同 `verify` 會核對左邊欄目錄同正文標題數目一致。同一個錯發現咗，已經發佈嘅書同排緊隊嘅書都要一齊改。

### 新書

未發佈過嘅書用 `scripts/wikisource_newbook.py`，一個工作目錄一本書，格式見 [新書逐頁發佈](references/metadata-and-api.md#新書逐頁發佈)：

```bash
python3 <skill>/scripts/wikisource_newbook.py <工作目錄> check    # 本機轉換，睇有冇問題
python3 <skill>/scripts/wikisource_newbook.py <工作目錄> mock     # 唔登入，試拼全書
python3 <skill>/scripts/wikisource_newbook.py <工作目錄> upload   # 共享資源未有原檔先用
python3 <skill>/scripts/wikisource_newbook.py <工作目錄> index
python3 <skill>/scripts/wikisource_newbook.py <工作目錄> pages    # 可以續跑；已有他人內容嘅頁唔會覆蓋
python3 <skill>/scripts/wikisource_newbook.py <工作目錄> preview  # 唔寫入；「全文相符 True」先可以寫主頁
python3 <skill>/scripts/wikisource_newbook.py <工作目錄> main
python3 <skill>/scripts/wikisource_newbook.py <工作目錄> verify
```

### 舊書搬遷

已經直接貼喺主頁嘅舊書，用 `scripts/wikisource_pages.py` 搬：

```bash
python3 <skill>/scripts/wikisource_pages.py prepare --library <文獻庫> --record MHxxxx \
  --mapping <文獻庫>/遷移/維基文庫逐頁對照.jsonl --workdir <工作目錄> \
  --decisions decisions.json --previous-text <上次發佈嘅館稿>
python3 <skill>/scripts/wikisource_pages.py publish --stage index --workdir <工作目錄>
python3 <skill>/scripts/wikisource_pages.py publish --stage pages --workdir <工作目錄>
python3 <skill>/scripts/wikisource_pages.py publish --stage main --workdir <工作目錄>
python3 <skill>/scripts/wikisource_pages.py verify --workdir <工作目錄>
```

- `prepare` 只讀網站同寫本機檔。全本轉換一次先切頁，驗證拼合同單頁兩種顯示，再比對主頁現版。`blockers` 有任何一項就唔准寫入。
- `decisions.json` 記低人手睇過嘅決定，冇理由嘅項目唔算數：
  - `書影`：整頁書影「處理」寫「留」或者「刪」，附「理由」。相片、組織圖、地圖同統計圖一律留。相片加「裁」（左、上、右、下像素）同「圖」（量度所用圖嘅闊高），用 `{{CSS image crop}}` 只顯示相片。一張兩幅就俾兩個框；三幅以上連圖題嘅留整頁，唔好拆散。「闊」超過 380 會自動加橫向捲動框，手機先唔會撐爆頁面。
  - `加圖`：館稿漏咗圖，或者書影集中擺喺文末，按館稿張次寫「說明」同裁框。工具逐個位試放，要全書文字分段、列表同表格完全冇變先收貨，放唔到就停手等人定位。舊位嘅書影同時寫「刪」，同一張又加圖又留書影會停手。
  - `主頁附圖`：主頁另附嘅本書書影，按共享資源張次逐張寫「刪」同理由。其他人加嘅圖一律攔住。
  - `空白`：館稿冇文字嘅張，逐張寫對圖「說明」。重出封面等文字寫入「不嵌入文字」，照錄喺 `Page:`，主頁用 `exclude` 略過。
  - `頁首`：改正已經唔啱嘅字句，例如「附原頁供核」。
  - `頁碼表`：冇 `-folio.json` 時，對圖之後寫 `<pagelist>`。
  - `已核`：逐項放行，例如 `頁界:96`、`一級標題`、`主頁圖片`，每項寫理由。圖片逐幅核准：`捨棄圖片:檔名|張次|說明` 係別人加而唔保留，`補回圖:檔名|張次|說明` 係新稿有而主頁現版冇。
- 另外上載嘅整頁書影冇張次，一樣要喺 `書影` 落決定。早前喺線上移走咗嘅圖唔會靜靜放返，要睇過編輯歷史確認係我方移走先核准。
- 換主頁中途停咗，重新 `prepare` 會保留已換而未有人改過嘅分頁。已換嘅頁俾人改返就停手。
- 館稿喺上次發佈之後改過，就用 `--previous-text` 俾返當時嘅稿，工具先分得清係自己更正定係其他人改過。
- 主頁現版同上次館稿有出入，代表有人改過：逐處核對，採納就先改館稿。
- 寫入次序固定係索引頁、逐頁、主頁。已有內容嘅 `Page:` 唔會覆蓋；討論頁有未確認睇過嘅修訂即停，連重新 `prepare` 都唔會放行；要由人睇過同回覆咗，先用 `--talk-seen <現行修訂號>` 繼續。冇機械人權限每次相隔 62 秒，有權限 6 秒，分段行、重複行都照計。用機械人帳號要喺 `prepare` 寫 `--account`，並用 `--watch` 加埋操作者帳號。
- 別人升咗校對等級而冇改字，照放行。改過字就要睇過，用 `--keep <張>:<修訂號>` 保留佢個版本。俾人清空嘅頁一律唔准換主頁。有刪除記錄嘅頁唔會自動重建，管理員同意先用 `--recreate <頁名>`。
- `verify` 用線上各張現文砌返應有全文，同主頁逐段比對，唔會因為有人改過就放寬。
- 分頁書：對照檔每頁寫 `分頁起點`，工具按起點分段嵌入。起點喺一張中間就用 `<section>`。每個分頁先換，根頁最後。
- 倒裝書（中文由前讀、外文由後讀）：對照檔寫 `閱讀次序` 同 `倒讀接頁`；發佈之後先發現嘅接頁再記入 `倒讀新接`，比對線上版時唔計。
- 換頁位將一句斬成兩段，要對圖接返，唔好因為線上版都係咁就照搬。接頁時書影連結要放喺整段之前或者之後，夾喺句中會令句子再斷開。
- 收藏機構嘅條碼、數位化聲明、藏書印、借書卡同後加編號唔屬原書，唔好錄入正文。
- 成批 `prepare` 要喺同一個程式內重用登入，兩冊之間停幾秒；逐冊各自登入好快撞 HTTP 429。

## 頁面架構決策（SEO ＋ GEO ＋ 維基文庫實務）

發佈前先按篇幅、結構與來源現況決定頁面架構，唔一刀切全塞單頁，亦唔將短書拆成空殼目錄＋碎片子頁：

1. **單頁全文（預設；適合 ≤ 約 10 萬字／~300 KB wikitext 嘅單冊專著、檔案與短篇文獻）**：
   - 全書留喺同一頁，權重、Wikidata 關聯同跨章脈絡集中，搜尋引擎同 AI fetcher 一次可讀全。
   - 唔好把幾萬字以內嘅短書拆成「幾百字目錄母頁＋一堆 2–5 KB 薄子頁」。
2. **實質根頁＋語義子頁（建議用於 > 約 15–20 萬字、多科合刊、分冊連載或逼近 `maxarticlesize` 2 MiB 上限嘅作品）**：
   - **實質根頁（嚴禁空殼目錄頁）**：根頁正文必須包含實質內容（書目背景、原件 PDF 來源、序言／凡例／導讀），並由 `metadata.subpages` 生成帶簡介嘅 `== 目錄 ==` 連去各子頁。工具會拒絕無實質正文卻設 `subpages` 嘅根頁。
   - **語義子頁（理想每頁約 2–6 萬字／~60–250 KB wikitext）**：按完整學科、門類或卷冊切分，唔按掃描頁碼機械割裂。若屬多科連載合刊（例如各冊輪流連載多門講義），先對照原 PDF 核實跨冊邊界與遺漏標題，優先按獨立學科（或明確分冊）整理，並理順不重複、不跳層嘅標題層級（`##` 起跳，勿將唔同科目嘅 `第一編`/`第二編` 扁平重複排喺同級）。
   - **維基文庫體例**：版權模板（`license_wikisource`）與分類（`categories`）放於根頁；報館、社團或集體輯刊可設 `override_collector` 改用 `{{Collection header}}` 免生紅鏈作者分類（見 `references/metadata-and-api.md`）。子頁喺 `metadata.json` 填寫 `section`、`parent_title`、`previous`、`next` 生成標準 `{{header}}` 互連（填咗 `section` 後 `Header` 會自動停用子頁重複分類，且無需重複貼版權模板），同時保留連回 Commons 原件 PDF 嘅縮圖作單頁溯源。
3. **既有條目邊界**：遇到其他人建立多年、已有站內外連結嘅既有多子頁作品，**唔得擅自強行合併並清空／刪走子頁**；可在授權下補實根頁提要與來源說明。只有新建或自己主導維護嘅作品，先按上述標準決定單頁或拆子頁。

## 一次性設定

使用 Python 3，依賴見 `scripts/requirements.txt`。先檢查現有套件；缺少時在技能目錄建 `.venv` 安裝，唔更改其他專案環境。

憑證檔預設 `~/.config/wikisource-publish/credentials.json`，必須為 `0600`。只檢查是否存在及權限，唔將內容打印、貼入對話或寫入工作紀錄。尚未設定時，請用戶在自己終端執行：

```bash
python3 <skill>/scripts/configure_credentials.py
```

專用 Bot Password 最少需要 `basic`、`createeditmovepage`、`uploadfile`；不需要覆蓋檔案或 highvolume 權限。不要索取主帳戶密碼。設定期間繼續完成本地準備與唯讀驗證。

**站外身份隔離與外發私隱攔截（強制）**：嚴禁喺任何維基媒體頁面（條目正文、討論頁、版本資訊欄、檔案說明或編輯摘要）寫入本機作業系統用戶名、本機路徑（`/home/...`、`/Users/...`）、GitHub／Hugging Face 帳號名或任何站外倉庫／Issue 連結；維基站內署名只准使用已登入嘅維基帳號名本身（或 `~~~~`）。工具喺 `prepare`、`publish` 及 `MediaWikiClient.edit`/`upload` 均內建硬性攔截（`scripts/privacy_guard.py`），除自動比對本機系統用戶名及本機路徑外，亦會讀取本機私密黑名單 `~/.config/wikisource-publish/privacy-blocklist.txt`（建議 `0600`，唔入 git，每行一個禁用字串），任何命中均於認證及傳送前直接中止。

## 準備書目及來源

**下面呢套 `wikisource_publish.py` 會將全文直接寫入主頁，只限全本人手校對嘅書**，`publish` 要加 `--human-proofread` 先會寫。AI 輔助轉錄嘅書用[逐頁轉錄](#逐頁轉錄)。`audit` 同 `prepare` 照用嚟做全冊核對。

1. 讀 Markdown metadata、標題、圖片引用及原 PDF，查目標頁現況。自動沿相對路徑收集圖片，唔要求用戶逐張提供。
2. Commons 連結可用正式 File 頁或原檔下載網址；本地 PDF 按 SHA-1 查重。核實來源、作者、出版年、版權模板。書目前言日期不直接當作出版日期，唔盲抄其他書嘅作者、卒年或授權模板。
3. 由代理整理內部 `metadata.json`（單頁、實質根頁或語義子頁欄位見 [references/metadata-and-api.md](references/metadata-and-api.md)），用戶正常只需要交書稿同 PDF。必要資料若無法查明，問實際缺項，不虛構。
4. 工作目錄用 Markdown 所在目錄下 `.ocr_work/wikisource-publish/<書名>/`（分頁時以該分頁命名免撞車），保存 wikitext、來源證據、原頁備份、媒體映射及版本號，不把憑證放入去。

```bash
python3 <skill>/scripts/wikisource_publish.py audit \
  --markdown /absolute/book.md --pdf /absolute/book.pdf \
  --review /absolute/work/review.json --metadata /absolute/work/metadata.json --workdir /absolute/work
python3 <skill>/scripts/wikisource_publish.py prepare \
  --review /absolute/work/review.json \
  --markdown /absolute/book.md --pdf /absolute/book.pdf \
  --metadata /absolute/work/metadata.json --workdir /absolute/work
```

`prepare` 只作遠端讀取及本地寫入。工具輸出 `publication.wikitext`、`conversion-validation.json`（含 `duplicate_h2_headings` 檢查）同 `preparation.json`（含 `layout_mode`、`wikitext_bytes`、`layout_advisories`）。另輸出 `coverage.json` 同 `coverage.md`。先檢查結果及生成內容，再決定是否按建議拆頁或理順標題層級。

如果圖片係已存在 Commons PDF 嘅完整頁面 render，代理逐張直接對原 PDF 視覺確認無裁切、旋轉或其他改動後，可以生成頁號映射，向 `prepare` 加 `--pdf-page-map /absolute/work/pdf-page-map.json`，直接引用原 PDF 指定頁。唔要求用戶另交映射。JSON 格式、來源證據及驗證方式見 [PDF 整頁重用](references/metadata-and-api.md#pdf-整頁重用)。

兩份 PDF 嘅雜湊唔同，先分開核實。只有逐張書影完全相同、只係封裝、純白頁位置或者無正文封底排喺封面後面有別，先用[同圖異檔核對](references/metadata-and-api.md#同圖異檔核對)。已經用逐頁轉錄嘅舊書，如果主頁漏接書末，照[接回書末轉錄](references/metadata-and-api.md#接回書末轉錄)用 `reconnect` 預演。保留原有逐頁校對等級同修訂。

## 圖片、文字及表格

- 全部圖片按原檔上載、按雜湊重用，或經明確頁號映射重用已核實嘅 PDF 整頁。保持尺寸、旋轉方向、裁切範圍、出現次序及圖說；已旋轉／裁切圖仍走原圖片檔案流程，唔以 PDF 整頁取代。缺圖必須報告，不略過。檔案說明連回來源 PDF，未知攝影者／繪者不冒稱書籍文字作者或上載者。
- 圖片 title 保留為工具提示；HTML img 嘅正整數 width 保留為顯示闊度，唔改原檔像素。其他未支援嘅屬性會明確報錯，唔靜靜忽略。
- 保留正文每個字、原有標點、異體字、段落、列表及疑字中括號；不重新 OCR、潤色或現代化。YAML 書目移入 header，書名 H1 由頁題承擔。
- Markdown 表格及 HTML table 都轉原生 wikitable。結構解析保留 th/td、rowspan、colspan、空白格、格內換行及文字；不能解析嘅結構明確失敗，不攤平或吞字。
- 工具透過中文維基文庫 `action=parse` 比對來源與輸出文字，以及每張表嘅格內容及合併關係。解析校驗時會暫時停用繁簡／異體字轉換，但依 `[[Wikisource:繁简处理]]`，**正式發佈頁面唔寫入 `__NOCONTENTCONVERT__`**，以免妨礙讀者切換簡體、繁體或「不轉換」。完整頁面預覽另檢查模板及圖片。
- 維基文庫單頁容量由站點即時設定（`maxarticlesize`）判斷；超限時保留完整稿並說明，唔偷偷截斷；長書應事前按「實質根頁＋語義子頁」分別 prepare 與發佈。

## 發佈及完成

```bash
python3 <skill>/scripts/wikisource_publish.py publish --human-proofread --workdir /absolute/work
# 用戶已授權更新既有同名頁時，加 --update-existing。
python3 <skill>/scripts/wikisource_publish.py verify --workdir /absolute/work
```

工具先完成圖片／PDF，再提交文章；新頁用 createonly，更新以版本號防衝突。只重用內容相同嘅檔案；同名異檔不覆蓋。不盲重送結果不明嘅寫入，不忽略所有 upload warnings。限流、驗證碼、權限不足或衝突時保存進度、指出實際原因。

成功提交後仍須完成瀏覽器驗收：

1. 打開正式頁面（若為根頁＋子頁套組，須逐一查驗根頁與各子頁），確認全文、PDF 縮圖、左邊欄 sticky 目錄、圖片、章節、`== 目錄 ==` 連結及 `previous`/`next` 導覽皆可讀無死鏈；觀察圖片完成載入，必要時捲至各圖觸發 lazy loading。
2. 逐張圖片核來源、尺寸及插入次序。獨立圖片檔案核原檔 SHA-1；PDF 整頁重用則核映射及原 PDF 雜湊、掃描頁號、實際頁面 render 同瀏覽器載入，唔要求生成縮圖與本地 PNG 雜湊一致。檢查代表性原方向、旋轉圖嘅實際顯示。缺圖及載入失敗數必須為零。
3. 所有表格通過格內容／合併關係比對；視覺檢查合併格表、寬表及長表首尾，確保無錯位、截斷或未解析原始碼。寬表可以局部橫向捲動，但內容不能被隱藏。
4. 將真實瀏覽器觀察另存 `browser-qa.json`，記錄所驗版本、圖片／表格結果及截圖位置。只有 API 與瀏覽器驗收均通過，才把 job 標為 complete。
5. 回覆頁面連結（含子頁清單，如有）、Commons PDF 連結及版本號，簡述保留嘅疑字、架構選擇理由與實際限制。唔只憑 API success 就宣稱完整發佈成功。

再次輸入相同稿件時，重用媒體並核對現頁；同內容不新增無意義修訂。若其他編輯者已修改頁面，先讀差異處理，唔強行覆蓋。

重跑先核對 Markdown、PDF、圖片、PDF 頁號映射及生成檔雜湊；本地資料改動後必須重新 prepare。文章未變時只作唯讀驗證，不重新登入或提交。MediaWiki 會移除文末換行，核驗只容許呢項差異，唔正規化正文空白或字形。

## 討論頁與 AI 輔助聲明規範

- **留言必須簽名**：喺討論頁（`Talk:`、`User talk:` 等）發表說明或回覆時，末尾必須加上 `~~~~`（僅 `{{Textinfo}}` 模板本身無需簽名）。
- **嚴禁覆蓋或刪除他人留言**：討論頁係多人共用記錄，新增說明一律使用 `append_talk_section`（`section=new`）接喺頁末，或於原留言下方以 `:` 縮排回覆；即使舊問題已解決，亦嚴禁改寫或移除其他人原有留言與簽名。
- **嚴禁擅自將非空討論頁改作重定向**：日後合併既有頁面時，若舊子頁嘅討論頁已含他人留言、版本資訊或簽名，不得直接整頁覆寫為 `#REDIRECT`，應先喺 `Wikisource:寫字間` 或相關討論頁提出討論。`MediaWikiClient.edit()` 內建討論頁保護（`TalkPageGuardError`），自動攔截覆蓋既有內容、將非空討論頁改為重定向及漏簽名。
- **AI 輔助編輯聲明口徑**：如需公開說明使用生成式 AI 輔助整理與校勘，只需簡明標示所用通用模型名稱（例如 Gemini Neon 或 Claude Opus 5.5）即可，無需細列內部 OCR 引擎名稱或本機腳本流水線細節，且嚴禁提及任何站外帳號、本機路徑或倉庫連結。

## 技能維護驗證

修改腳本後運行 `python3 -m unittest discover -s <skill>/tests -v`，並用真實書稿作唯讀 prepare 驗證。授權發佈本身可以作實際驗收；不要重傳其他已完成書籍作測試。
