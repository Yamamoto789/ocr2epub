# OCR2EPUB Next · 0.5.0-alpha.4

Next 是可與 v0.4.0 並存的 Tauri 2 桌面版。正式建置會將 React 與 TypeScript 前端嵌入執行檔，使用系統 WebView，不需啟動 Streamlit、連上網站或另裝 Python。原本的 CLI、網頁試用版與桌面版仍可單獨使用。

## 使用

- Apple Silicon 需 macOS 15.8 或更新版本。解壓縮後啟動 `OCR2EPUB Next.app`。本機測試版只有 ad-hoc 簽名，未經 Apple 公證。
- Windows 10 / 11 x64 需要 WebView2 Runtime 和 Visual C++ x64 Runtime。解壓縮整個目錄後啟動 `OCR2EPUB Next.exe`，保留相鄰的引擎目錄及 DLL。測試版未簽章。
- 拖入一份 PDF 或按「選擇 PDF」，設定書名、繁中、簡中或英文，選整本或輸入頁碼，例如 `1-5,8,12`。支援本機 Tesseract，Mac 預設使用 Apple Vision。中文預設逐頁比對掃描文字層。關閉「智慧選擇文字層」後，優先沿用可用的 PDF 文字層。
- 「多輪校對報告」限整本書。選用 Apple Vision 時會比對兩種 Vision 解析度和兩種 Tesseract 設定。單用 Tesseract 時會比對兩種 Tesseract 設定。中文會再以離線 BERT 評分。完成後按差異可查看原頁，每批顯示 30 筆。預設僅標示差異，中文可選擇自動修正並另存校正版。
- 預設輸出到文件目錄下的 OCR2EPUB。每次會建立獨立子目錄。請閱讀最終的 `書名.epub`，另有逐頁文字 `pages.json`、驗收報告 `acceptance.json`及選用的 `proof/proof.json`。校對失敗時會保留已轉好的 EPUB 並提示。
- 停止會中止目前的工作程序，未完成的目錄可能包含中間檔。重新選擇相同的 PDF 和辨識設定即可重用已快取的頁面。輸出和快取可能含有書稿文字，請選擇合適的本機目錄。若系統把「文件」同步至雲端，請自行改選非同步目錄。

## P5 本機字形驗證與校正版（選用）

在整本中文書開啟「多輪校對報告」，勾選「自動修正高把握錯字（選用）」。預設關閉。換檔、改成英文或關閉校對會清除選擇。直接呼叫引擎時設定 `options.proof` 與 `options.autoCorrect` 為 `true`。無需連線或另裝 DeepSeek。P4 仍是獨立的選項。

- 只考慮單一漢字替換。必須有本機 OCR 提出該字，其他有提出替代文字的輪次也須相容。BERT 首選須相符、訊號為 `ocr_agrees` 且分數至少 0.75。若有第二次模型判讀或 P4 視覺讀法，衝突時保留原文。排除數字類、標點、增刪、純語境建議和衝突的重疊範圍。人名、專有名詞仍可能被誤改。
- 用兩側各三個非空白字定位 400 DPI Tesseract 字框。相鄰一個字不同時，要求兩側各四個字中七個相符。重複位置或無可靠分隔的共用字框會略過。以本機字型繪製原字及候選，將墨跡裁切、重採樣、平滑，再比較餘弦相似度。只使用系統字型時，候選至少 0.85 且比原字高至少 0.08 才會另存。分數只反映字形相似，不能當作正確機率。字型、平台及掃描品質都會影響結果。
- macOS 嘗試宋體與黑體，Windows 嘗試中易宋體、微軟雅黑、細明體及微軟正黑體。缺字或缺少字型時保留原文。啟用時才另外快取帶有文字與座標的 `.boxes` 檔，與同頁 OCR 快取一樣應視為私人資料。舊快取可按需補取字框。
- `checked` 是進入字形檢查的候選數，包含無法取得分數的項目。成功完成檢查會寫出 `corrections.json`，含來源雜湊與逐筆套用紀錄。只有確實改字才產生 `corrected.epub`。書名剛好為 corrected 時會為原檔加上 -original。原版 EPUB、`pages.json` 和 `acceptance.json` 均保留。校對清單可分別查看「已自動修正」和「待確認」。
- `proof/proof.json` 仍以原文的 Unicode 字元為位置單位，從零起算。若能定位，`glyph.box400dpi` 是原頁左上角為原點的像素座標 `[x,y,width,height]`。請對照原頁確認字形，尤其是繁簡異體、翻印模糊和特殊排版。

## P6 參考本書字形

開啟中文多輪校對與「自動修正高把握錯字」後，預設勾選「參考本書字形」。取消後只用 P5 系統字型。直接呼叫引擎可設定 `options.bookGlyphs: false`。自動修正本身仍預設關閉。啟用 P6 保留 P5 對 OCR、語境、數字、重疊差異與視覺讀法的限制。

### 樣本來源

只收集與待查原字、候選字有關的字形。每個樣本連同前後各兩字，去除空白後必須在原文、所有啟用的本機辨識輪次與 Tesseract 逐字框中唯一相符。排除校對報告有爭議的字元，排除重複上下文。先收集，再決定是否改字。已改的文字不會成為樣本。少於四頁時直接沿用 P5。

每個字每頁最多收兩個樣本，每字最多 16 個，全書最多 4096 個。只在這次轉換中使用，結束即釋放。樣本庫不寫入檔案，也不會訓練或更新 BERT。原先的文字與字框快取仍可能含有私人資料。舊快取缺少字框時，採樣頁需額外重新辨識。

### 比對和決策

- 樣本與待查字各自按局部灰階的第 15 和第 99 百分位調整紙色、墨色。對比過低時略過。將有效墨跡正規化至 40 × 40，允許水平及垂直各偏移一個像素。相似度採餘弦值，位移不折返，保留邊緣能量。
- 完全排除本次待查頁面，再取每頁最高相似度。每個字以第三高的不同頁分數作為書內分數，少於三頁就不給分。樣本個數可能大於可投票的頁數。
- 原字與候選都有書內分數時，候選至少 0.92 且領先 0.065 才能支持修正。若系統字型反而支持原字至少 0.03，書內樣本不追加修正。
- 缺少原字的書內分數時，候選至少 0.95，且系統字型若有結果也須支持候選至少 0.04。反過來，若原字書內分數至少 0.92，候選缺分或領先幅度不超過 0.025，會擋下原本通過 P5 的修正。其餘情況沿用 P5。分數是圖像相似度，不能當作辨識正確率。
- 報告和修改紀錄的 `glyph.book` 包含樣本數、分數與判斷。`originalReferences` 和 `candidateReferences` 各保留最多三個不同頁面的頁碼、400 DPI 字框及分數，方便回查。`correction.book` 的 `compared` 計入至少一側得到分數的位置，`applied` 計入有書內證據支持的已套用修正，可能與系統字型支持的修正重疊。`vetoed` 是書內樣本阻止的 P5 修正數。
- 重複的 OCR 誤讀、異體字與不同字型混排仍可能影響結果。建議逐處對照原圖。開關比較時，使用同一份 PDF、相同語言、模型和批次。請分別檢查原版雜湊、修改紀錄與校正版實際文字。

## P7 字框定位與原頁覆核

開啟整本中文書的「多輪校對報告」和「自動修正高把握錯字」後，原頁字形比對會自動使用新定位。取消「參考本書字形」仍可使用字框定位。沒有勾選自動修正時，仍可從差異清單跳到原頁，但不會為此額外擷取字框。

在「已自動修正」或「待確認」點選有字形資料的項目，左側會跳到原頁並標出位置，右側顯示局部放大圖。綠色實線是比對用字框，橘色虛線是有差異的 OCR 原框。只見虛線表示沒有可靠的最終位置。再次點選或切換批次可收起。放大圖來自長邊 1080 像素的預覽，細小筆畫請回到 PDF 核對。

- 引擎先用既有的雙側文字定位和共用字框分割取得起點。在局部灰階圖依深淺分離墨跡，以八連通區域去除孤立雜點，再用橫向投影找文字行、縱向投影找筆畫間隙。依鄰字中心間距、原框重疊和相鄰 OCR 框選取字形。切字不使用候選字的字型或分數。書內參考樣本也採用相同定位。
- 目前針對橫排中文。相鄰墨跡黏連、近似等距或定位不明的項目保留人工覆核。缺少可用字距時，只允許外形合理的原有定位。直排、斜行、跨欄與字框完全落在別字上的情況仍可能無法定位。
- 書內比對將墨跡等比置中於 40 × 40 畫布。系統字型先按相同比例比較。只有候選已領先、掃描字和同一字型的兩個模板都接近方形（短邊至少為長邊的 80%），才額外比較方形適配，原字和候選各取較高分。P5、P6 的採用門檻不變。
- 在 `proof/proof.json` 內，`glyph.segment` 包含 `method`（`refined`、`fallback`、`uncertain`）、`reason`、`pageSize` 和 `rawBox`。有最終字框時記於 `glyph.box400dpi`。兩框皆為左上角起算的像素 [x, y, 寬, 高]，應按實際頁面尺寸換算，長邊上限為 6400 像素。缺乏定位資料的舊報告仍可閱讀。字框與相似度只供核對，無法據此推算全文準確率。

在 `native` 目錄執行 `node --test src/*.test.mjs`、`cargo test --manifest-path engine/Cargo.toml glyph` 及 `cargo test --manifest-path src-tauri/Cargo.toml` 可驗證定位、字形比對和報告相容性。桌面測試須先依下方說明建立前端資源。

## P10 點擊 PDF 印刷目錄

整本轉換時，保留「目錄自動對版」即可。打開 indexed.pdf，在原書的目錄頁點章節主標題，或用側欄書籤跳到同一個正文頁。文字、掃描畫面和原檔都會保留。EPUB 繼續使用內建章節目錄。

引擎優先讀取 PDF 文字位置，掃描圖缺少可用文字位置時使用選定的本機 OCR。PDFium 負責轉換裁切和旋轉後的座標。只在可信目錄頁中有至少兩項依序匹配時新增透明的內部連結。重複標題、已有連結重疊、無法定位的文字會略過。雙欄、直排、跨行副標和只有單項的目錄頁可能沒有可點區域，仍可使用側欄。最多處理 48 個候選頁。contents.json 的 summary.printedLinks 表示本次新增的連結數，不包含已存在的連結。

## P9 目錄自動對版

開啟「目錄自動對版」後，EPUB 的章節目錄和 PDF 側欄書籤共用同一份目標頁清單。落點是原始 PDF 檔案中的頁序，從 1 起算。印刷第 1 頁前面若有 18 頁封面和前言，第一章應開啟 PDF 第 19 頁。重排式 EPUB 的閱讀器頁碼會隨字級和螢幕變化，以目的頁開頭的錨點為準。

* 整本轉換時找出可用章節，建立 EPUB 3 的 toc 與 page-list，並在同一資料夾另存含內建書籤的 indexed.pdf。使用原頁面物件，追加目錄資料，回讀標題、層級和目標頁成功後才交付副本。原檔不變。校正版 EPUB 沿用相同目錄。
* 優先使用有效的章節書籤。若至少兩處獨立正文標題證實同一頁差，且調整後頁序不倒退，只移動有標題證據的書籤。只有頁碼或前言時，從原始分行文字匹配印刷目錄和正文標題。輸出的 contents.json 可供核對。PDF 副本採用新的書籤樹，原始檔內的舊書籤仍在原檔。只匯入有本機頁面落點的書籤，排除外部連結。
* 選頁時只輸出範圍內的 EPUB 導航。沒有可信章節時回到原頁碼導航，不輸出 PDF 副本。偵測到簽章、加密或寫入驗證失敗時保留 EPUB，顯示 PDF 警告。書籤跳到章節所在頁，不變動頁面像素、PDF 文字或原目錄頁內容。
* 直接呼叫引擎可設 options.autoToc 為 false，停用新目錄處理。

### P9 文字層與校對

中文文件預設開啟「智慧選擇文字層」。保留原生排字頁。當可用的文字層覆蓋在大幅掃描圖上，先比對 OCR，再以另一種解析度核對。只有候選文字覆蓋完整、信心足夠，且高解析度結果更支持 OCR，才替換該頁來源。判定紀錄在 layers.json。此模式會增加掃描 PDF 的處理時間。關閉智慧選擇可保留 P8 的文字層優先模式。強制重新辨識時忽略內嵌文字。兩個選項分別對應 options.smartLayer 和 options.force。

「多輪校對報告」會另外比對中文句尾附近的註腳號碼。兩側上下文必須唯一，放大讀法有差異時再嘗試 480 DPI（受圖像尺寸上限約束），每本最多精讀 64 頁。註腳只列入人工核對，報告中的 footnote 項保留各次讀法。數字仍禁止自動改寫。

開啟中文自動校正後，若候選字形小幅領先，需同時滿足兩套引擎共四次讀法相同、雙重字框一致、語言模型與局部重讀均有強證據，且書內字形沒有否決，才可採用加權結果。語境、字形、局部重讀的權重分別為 40%、35%、25%，分數門檻 0.92。此分數不能作為準確率。單獨使用 Tesseract 時仍沿用原有判定。

## P8 雙重定位、整行對齊與局部重辨識

沿用 P7 的「整本中文書 → 多輪校對報告 → 自動修正高把握錯字」。自動修正仍預設關閉。按下差異可查看這次用了哪個引擎、是否進行整行對齊及局部讀法。自動採用的文字只寫入校正版。

1. 選用 Apple Vision 時，對通過初步文字條件的頁面擷取 Vision 逐字位置，與 Tesseract 的詳細模式分別定位。在 Windows 或只選 Tesseract 時，詳細模式找不到可用字框才改用自動分區。兩種 Tesseract 排版結果來自同一個引擎。
2. 先使用既有的嚴格上下文定位。失敗時，在頁內逐一評估候選字，從兩側各取最多 48 個字元，用帶狀動態規劃處理漏字、多字與相鄰替換。忽略空白與標點，檢查實際行內覆蓋及雙向唯一性。兩側都須有足夠相符的文字。定位後仍以 P7 的橫排墨跡切字。兩組可用字框交並比低於 0.5 就交給人工確認。
3. 新定位或未達自動修正條件的可用字框，會從 PDF 重繪局部區域再讓 Tesseract 以單字模式讀取。局部圖在實際頁面像素格上放大兩倍，一般相當於 800 DPI。原始掃描缺少的筆畫未必能恢復。每頁最多 16 次，每本最多 512 次。
4. 新找回的位置仍需通過原有字形、OCR 及語境條件，且局部只讀到一個相同候選漢字、Tesseract 信心值至少 80 才能採用。信心值不是正確機率。局部判讀沒有單獨改字的權限。設定關閉、字框衝突、讀法不明或達上限都不會因此改寫原文。

在報告的 `glyph.anchors` 可看詳細模式與第二組定位結果。每個結果含 `rawBox`、`box` 和 `alignment`。沒有取得候選位置的來源為 null。兩框衝突時 `conflict` 為 true。局部讀法記在 `glyph.retry`，包括狀態、信心值和是否來自重新定位。第二組字框按文件、語言、頁碼、實際尺寸和引擎模式分別校驗並快取，舊快取可繼續使用。字框快取及校對紀錄含原文，請留在本機。局部圖只在記憶體內處理。

段落字元錯誤率與單字誤改、漏改的量測方式見 [評測說明](benchmark/README.md#固定原頁標註)。

## P4 視覺複查（選用）

選擇整本書並開啟「多輪校對報告」，在「視覺模型複查」選擇服務。預設關閉。先照常輸出 EPUB，完成本機比對後才送出頁面影像。沒有服務、拒絕連線、轉錄失敗或讀法不一致時保留原始文字。報告只供核對，請勿批次套用候選。

| 服務 | 模型與準備 |
| --- | --- |
| 本機 Ollama | 先安裝並啟動 Ollama，執行 `ollama pull deepseek-ocr:3b`。預設使用 11434 埠，這是第一代模型。 |
| 本機 vLLM | 在支援的環境提供 `deepseek-ai/DeepSeek-OCR-2` 的 OpenAI 相容視覺服務，預設使用 8000 埠。 |
| Novita | 固定使用 `deepseek/deepseek-ocr-2`。輸入當次使用的金鑰，或在啟動程式前設定 `NOVITA_API_KEY`。 |
| 其他 OpenAI 相容服務 | 填入完整的 `/chat/completions` 位址和支援圖片輸入的模型名稱。外部端點必須使用 HTTPS。 |

桌面版不內附視覺大模型，也不會自動啟動或下載它。服務須能讀取 base64 PNG 並傳回 `choices[0].message.content` 字串。Ollama 和 vLLM 預設只允許回環網址。請確認本機服務不會轉送資料。Novita 或自訂相容服務須每次同意傳送影像。金鑰只在記憶體與標準輸入中傳遞，不寫入指令列、報告與快取。不要在網址或模型欄填入金鑰。

- 「智慧選擇」優先檢查文字異常稀少、讀法衝突、長段差異及可能漏字的頁面。預設 20 頁，最多 5000 頁，可同時發出 1 至 4 個請求。「整本書」按頁序複查至上限。
- 對集中的疑點，可依文字位置和水平墨跡行估算區域。找不到可靠區域會傳整頁。局部讀法須有兩端唯一文字可定位，否則不加入建議。整頁模式一律傳整頁。未對複雜表格和直排做專項還原。
- 讀法按相同位置比對，忽略寬度、空白差異。相同引擎的不同解析度只計為一類。僅視覺模型提出的差異列在最後。辨識來源數不代表正確機率。
- `proof/proof.json` 的 `summary.visual` 記錄實際請求次數、快取命中、失敗及用量，`visualPages` 記錄各頁情況。僅 Novita 在用量完整時按每百萬輸入和輸出 token 各 US$0.03 估算，實際費用以服務商為準。異常回應最多重試一次，頁數上限不等於計費請求上限。
- 本機 `visual-v1` 快取按服務、模型、版本及實際圖片內容區分，可能含書稿。中斷後以相同設定重跑可使用已存讀法。模型名稱不變但模型實體變動時請更換名稱或快取位置。

直接呼叫 Rust 引擎時，可在 `options` 中加入以下設定。其餘欄位沿用整本書轉換請求。

```json
{"proof":true,"visual":{"provider":"ollama","endpoint":"http://127.0.0.1:11434/v1/chat/completions","model":"deepseek-ocr:3b","scope":"smart","crop":true,"limit":20,"workers":1,"consent":false}}
```

## 硬體加速

- 「硬體加速」預設為「自動」。PDFium 的 BGRA 像素直接轉成灰階，免去中間 RGB 緩衝區的重排。Apple Silicon 使用 NEON，Windows x64 使用 AVX2 或 SSE2，沒有適用的指令集時使用通用轉換。預覽和 EPUB 內的彩色原頁維持原處理方式。
- macOS 的中文 BERT 在記憶體內拆分固定版本的 ONNX 模型。編碼器照常處理整個上下文，最後一層只對需要預測的位置使用 Apple Accelerate 矩陣乘法。Apple Silicon 的編碼器最多使用 4 條執行緒。Windows 的 BERT 預設使用 ONNX Runtime CPU，在最後一層矩陣乘法之前以 GatherND 取出要預測的位置，省去其餘位置的詞表計算。這些設定不保證使用 GPU 或神經網路引擎。Apple Vision 仍由作業系統自行調度。
- 預設的 `accelerate` 和 `masked` 後端將固定模型的 12 層自注意力改用 ONNX Runtime 的 `QAttention`。引擎在記憶體內按查詢、鍵、值的順序合併權重、偏置、每個輸出通道的量化比例與零點。各列等長且沒有補位，因此可省略全為零的注意力偏置。校對用的遮罩字仍會送進模型，所有上下文和 12 層都保留。磁碟上的模型檔不變。
- 設定 `OCR2EPUB_ENCODER=standard` 可在相同後端、相同批次下切回上一版編碼器，方便測速或使用缺少 `QAttention` 的執行階段。兩版分別使用 v2 和 v1 快取，升級後首次使用新版需要重新評分。相容模式仍走原始模型。
- 「相容模式」採用通用灰階轉換與完整的 CPU 模型。若要對照 alpha.3，使用此模式和批次 1。兩種模式的浮點數可能有差異，中文模型快取依推理後端與批次分開。報告的 `summary.model.backend` 表示評分方式。校對只會提供候選，原文不會被模型改寫。
- 「校對模型與加速」可選 4 層（`tiny4`）或 6 層（`tiny6`）中文 RoBERTa。兩者都用 CPU 的 INT8 推理，只影響中文多輪校對。自動模式保持 12 層。小模型固定使用融合注意力。切換模型不共用分數快取。
- 實驗選項「中文混合」（`hybrid`）使用 6 層模型初篩全文，再讓 12 層模型逐字複查每頁最多 24 個單字或標點爭議，優先處理不確定讀法。另抽查最多 8 個無爭議位置。需要同時安裝 6 層及 12 層模型。兩階段分開快取原始分數。報告的 `summary.model.reviewer.counts` 記錄複查、抽查、略過與判斷變化的次數。
- 校對清單優先顯示有 OCR 讀法支持的建議，純模型推測另行標示。疑似漏字仍需對照原稿確認。所有模式都保留原文。只有另行開啟 P5 才會嘗試輸出校正版。
- 小模型在 OCR 單字判讀不一致且原本沒有明確訊號時，對單字或常用標點分歧再做一次單點遮罩，每側取最多 18 個字元，每頁上限 24 處。模型首選必須與 OCR 候選相符。標點要求機率至少 0.65，替換還要與原字的 logit 差至少 1。只提高提示優先順序。可用[合成測例與頁面測速工具](benchmark/README.md)檢查漏報與誤報。
- 「硬體校對（實驗）」使用 Core ML（macOS）或 DirectML（Windows）。僅影響中文 BERT。固定 194 個位置，保留原始上下文，以注意力遮罩排除填充位置。引擎依各通道比例還原 73 個稠密層的權重，使用浮點激活值，與動態量化版的預測可能不同。硬體模式逐列執行，桌面介面使用批次 1。模型檔、書稿與預設模式不變。
- Windows 使用獨立的 DirectML 執行階段，需相容顯示卡與驅動程式。Mac 使用 Core ML NeuralNetwork 模型，可選 CPU/GPU 或 CPU/ANE（Neural Engine）配置。系統及 ONNX Runtime 可把部分運算留給 CPU。首次編譯與資料搬移可能使硬體模式更慢。Mac 會在應用程式快取下保留編譯模型。若後端無法載入，請切回「自動」。
- 排程器把 `options.acceleration` 傳給引擎的 `OCR2EPUB_ACCEL`。可用 `auto`、`cpu`、`tiny4`、`tiny6`、`hybrid`、`hardware` 及 Mac 專用的 `ane`。直接執行引擎可選 `coreml`（Mac）、`directml`（Windows），或以 `masked` 在 Mac 測試局部詞表投影。硬體模式下，`OCR2EPUB_ORT_PROFILE` 可指定本機效能紀錄的檔名前綴，以確認運算分配。Mac 可用 `OCR2EPUB_COREML_CACHE` 指定編譯快取的上層目錄。報告中的後端名稱表示選用的推理路徑，不代表全部算子都在 GPU。

## 跨版本增量校對

- 原有逐頁快取仍然有效。讀到舊頁時會建立可重用的視窗，無需載入模型。換封面、改書名或調整頁序後，同一快取目錄中的各版本和書籍都能重用內容相同的視窗。
- 每個視窗為 160 個可見字元，左右各帶最多 16 個字元。鍵包含模型版本、平台、後端、分批設定、分組方式、視窗邊界及文字內容的雜湊。空白改動會重算原文偏移。替換一字通常影響一個視窗，靠近邊界時會影響兩個。插入或刪除可見字元會移動後續邊界，該頁後續視窗可能都需重算。
- 漏字評分另按左右各 18 個原文字元範圍內的可見內容重用。每次報告仍會重新比對 OCR 證據。快取校驗失敗會重新計算，新增視窗快取若無法寫入仍可使用整頁快取。
- `bert-windows-v1` 不保存原始視窗文字，但會保存分數及部分預測字。快取應視為私人資料，目前不自動淘汰。關閉程式後可刪除該資料夾，之後使用時會重建。

## 並行處理與模型精度

- 「並行程序上限」預設為自動。依作業系統提供的可用邏輯核心數取一半，最少一個、最多四個。介面在自動模式下會讓少於八頁的文件或輸入單一頁碼的任務依序執行。低記憶體電腦可手動選 1。這個設定限制同時執行的工作程序數，模型內部仍可使用多個執行緒。
- 開啟「強制重新辨識」並選 Tesseract 時，Rust 先把所選頁碼交錯分給不同程序，每個程序獨立開啟 PDF 並重用自己的 Tesseract 實例。智慧選字會逐頁檢查內嵌文字層再決定是否進行 OCR，避免預先辨識不需要的頁面。
- 啟用多輪校對時，Rust 會在 EPUB 產生後並行安排 Tesseract 300 和 400 DPI、選用的 Vision 360 DPI 及 BERT。Vision 288 DPI 會優先重用轉檔結果。含內嵌文字頁的書會將缺少的 288 DPI 辨識也排入並行工作。多程序進度按各工作完成比例加總，並非預計剩餘時間。各程序先驗證快取，僅重算缺少或無效的資料。最後依頁序驗證快取、補跑遺漏或失敗的頁面並產生報告。若校對仍失敗，可保留已轉好的 EPUB。
- 「BERT 批次大小」只在中文多輪校對顯示。預設 1 讓每組遮罩獨立推理。2 至 4 將同一個文字視窗內的多組遮罩合併推理。量化模型的輸出可能改變，亦可能耗用更多記憶體或變慢。不同批次大小各自快取。桌面版由視窗設定決定。
- 詞表評分使用分塊最大值與快速指數求和。若機率的誤差範圍跨越六位小數的捨入邊界，就按原始順序重新計算指數和。維持第一個最高分詞條勝出的規則。
- 漏字預測與逐字評分分開快取。每次校對仍會比對各輪辨識，只重算文字有改動、快取損壞或尚未預測的漏字位置。快取命中不會沿用舊的 OCR 投票結果。若要徹底刪除某本書的模型快取，漏字快取位於同一個模型快取目錄的 `gaps` 子目錄。
- 若要測量首次速度，請使用新目錄。若要測量重跑，保持 PDF、書名、辨識設定及快取目錄不變。校對報告的 scans 記錄各輪的文字頁數。下方基準程式的 preparation 則列出預先執行的各項工作與耗時。並行工作時間彼此重疊，請用最末筆 elapsed 作為全程秒數。

## 程式邊界

`src/main.tsx` 負責預覽、狀態與校對清單。Rust 的 `src-tauri/src/main.rs` 與 `src-tauri/src/scheduler.rs` 管理檔案選擇、工作程序、取消、進度通道和上一次輸出的校對資料。每次只容許一項工作。執行檔與引擎位置由 Rust 決定。前端沒有通用 shell 或檔案系統權限。

桌面程式只會啟動同一套件內的 `ocr2epub-engine`。這是每個請求一個程序的 Rust 執行檔，從標準輸入讀取一份 UTF-8 JSON，以 `OCR2EPUB:` 為行首回傳進度、結果或錯誤。預設轉換及校對無需 Node、Python 或網路。開啟視覺複查後會連線至指定服務。舊版 Python 程式保留供 CLI、Streamlit 和回歸對照使用。

- PDFium 在每個程序內開啟一份來源文件，單頁產生預覽或 OCR 像素。OCR 會使用 Tesseract C API 或 macOS 的 Vision。Vision 由極小的 Objective-C 橋接層發送系統請求。程式使用本機 OCR 語言資料，中文校對會比對模型和詞表的 SHA-256。
- 逐頁 OCR 快取按 PDF 內容、語言、辨識輪次、頁碼和快取版本分開，重讀時檢查完整性。模型快取另以 EPUB、模型版本、批次和原文核對。各程序分開讀取整份 PDF，記憶體不足時設為單程序。
- Rust 產生可重排 EPUB 3。文字頁依英文或中文標點重排，低信心短文或疑似只有頁尾的頁面保留原圖。這是一般橫排書籍的測試版，插圖和正文混排、直排、多欄、表格與公式仍需核對。更換 PDF 渲染與段落處理後，OCR 結果可能與 alpha.2 不同，舊校對決定不可直接套用。
- 校對清單會優先顯示模型提示，分別列出 OCR 候選與 BERT 預測。報告提供頁碼和字元位置，P5 能定位的候選另有原頁字框。轉換驗收只涵蓋格式、頁面與可疑文字，無法證明正確率。

## 開發與驗證

在 native 目錄使用 Node 22.12 以上、Rust stable、平台 C 編譯工具與 Tauri 2 系統依賴。Windows 使用 MSVC。以下為發行模式建置，預設兩個 crate 各自使用 target 目錄。使用 CARGO_TARGET_DIR 時請相應調整路徑。

```sh
npm ci
npm run build
cargo build --locked --release --manifest-path engine/Cargo.toml
cargo build --locked --release --features custom-protocol --manifest-path src-tauri/Cargo.toml
cargo test --locked --release --manifest-path engine/Cargo.toml
cargo test --locked --release --features custom-protocol --manifest-path src-tauri/Cargo.toml
```

檢查所有 RGB 色值並量測單頁灰階轉換，可在目標機器執行下列指令。測量全流程時須另用同一份 PDF、頁碼、批次與並行設定，分開建立空快取，交替執行兩種模式。請一併比較 EPUB 雜湊、模型提示和總耗時。

```sh
cargo test --release --locked --manifest-path engine/Cargo.toml pdf::luma -- --include-ignored --nocapture --test-threads=1
```

以同一套已打包的模型與執行階段驗證 BERT。將 `OCR2EPUB_TEST_RESOURCES` 設為引擎資源目錄。以下指令使用 POSIX shell，Windows 可用 PowerShell 設定相同環境變數。第一項測試涵蓋標準與批次推理、缺字、損壞的快取及捨入邊界，第二項比較完整與局部詞表計算路徑的參考輸出。使用預設或 `masked` 後端時，`real_model_attention_parity` 會逐值核對融合前後在短句、長視窗及批次 1 至 4 的遮罩位置詞表輸出。

```sh
cargo test --release --locked --manifest-path engine/Cargo.toml bert:: -- --include-ignored --test-threads=1 --nocapture
for mode in cpu masked; do
  OCR2EPUB_ACCEL="$mode" cargo test --release --locked --manifest-path engine/Cargo.toml real_model -- --ignored
done
```

### 準備離線依賴

專案根目錄下的 `resource/tessdata_fast` 應含 eng、chi_sim、chi_tra 三個 traineddata，`.models/bert-base-chinese` 應含 model_quantized.onnx 和 vocab.txt。可沿用舊版資料，參考 [模型說明](../LOCAL-PROOF.md)。本機預覽版另需 `.models/uer4/model.onnx` 與 `.models/uer6/model.onnx`，請參考[小模型建置與權重說明](models/README.md)。建立獨立的 deps 目錄，將各平台對應的原生函式庫與授權聲明放入。

- macOS arm64 需要 libpdfium.dylib、libonnxruntime.dylib 及 Homebrew Tesseract 5。可用 TESSERACT_DYLIB 指定其他安裝位置。打包時收集其依賴，改成隨應用程式載入，再以 ad-hoc 簽章驗證。
- Windows x64 除原版 onnxruntime.dll 外，另需從 onnxruntime-directml 1.24.4 的 win_amd64 套件放入 onnxruntime.dll（另命名為 onnxruntime-directml.dll）、DirectML.dll、onnxruntime_providers_shared.dll 與對應授權文件。還需要 pdfium.dll、tesseract50.dll 及 leptonica-1.82.0.dll。GNU 建置時 WebView2Loader.dll 應在主程式旁。
- 本次驗證取用 pypdfium2 發行檔內的 PDFium 原生庫（macOS 5.9.0 和 Windows 5.16.1）、ONNX Runtime 1.32.0 的原生庫及 Windows NuGet Tesseract 5.2.0 的 x64 DLL。毋須安裝 Python 套件。請將對應的聲明、授權及第三方文件放在 deps/licenses。測試包尚未公證，對外發行前須複查授權、簽章及實機測試。

### 打包與執行

以下兩組命令各在相應平台執行，使用尚未建立套件的輸出路徑。開發模式可以把打包後的 engine 資料夾複製為 native/runtime，再執行 `npm run tauri dev`。

```sh
node package.mjs macos src-tauri/target/release/ocr2epub-native engine/target/release/ocr2epub-engine deps ../../next-mac
app="../../next-mac/OCR2EPUB Next.app/Contents"
node test-engine.mjs "$app/Resources/engine/ocr2epub-engine"
node test-visual.mjs "$app/Resources/engine/ocr2epub-engine"
OCR2EPUB_TEST_RESOURCES="$app/Resources/engine" cargo test --locked --release --manifest-path engine/Cargo.toml -- --ignored real_model
"$app/MacOS/ocr2epub-native" --self-test
```

```powershell
node package.mjs windows src-tauri/target/release/ocr2epub-native.exe engine/target/release/ocr2epub-engine.exe deps ../../next-win
node test-engine.mjs "../../next-win/OCR2EPUB Next/engine/ocr2epub-engine.exe"
node test-visual.mjs "../../next-win/OCR2EPUB Next/engine/ocr2epub-engine.exe"
$process = Start-Process -FilePath "../../next-win/OCR2EPUB Next/OCR2EPUB Next.exe" -ArgumentList "--self-test" -PassThru -Wait
if ($process.ExitCode -ne 0) { throw "Desktop self-test failed" }
```

整合測試會清空子程序的 PATH，使用合成的兩頁英文 PDF 驗證原生引擎、快取損壞修復、選頁與校對。桌面自測會開啟 WebView、預覽、強制執行 OCR 並讀回校對清單。測試輸出留在系統暫存目錄供診斷。

## 使用相同 Rust 排程測速

在 native 目錄執行以下命令，使用受信任的打包版 engine 及本機 JSON。Mac 的 engine 在 App 的 Contents/Resources 下，Windows 則在執行檔旁邊。請使用絕對路徑，將輸入、輸出和日誌留在版本庫外。

```sh
cargo run --manifest-path src-tauri/Cargo.toml --locked --release --features custom-protocol --example benchmark -- "/path/to/engine" "/path/to/request.json"
```

```json
{
  "action": "convert",
  "path": "/path/to/sample.pdf",
  "folder": "/path/to/output",
  "cache": "/path/to/cache",
  "options": {
    "engine": "tesseract", "language": "zh-Hant", "title": "測速",
    "force": true, "proof": true, "pages": "all", "workers": 4, "batch": 1, "acceleration": "auto"
  }
}
```

這個範例直接呼叫 Rust 排程器，不計入視窗操作，也不套用介面的短文件判斷。workers 為 0 時採用 CPU 自動上限，1 時走單程序。最後一行 result 包含輸出路徑、驗收狀態及校對警告。完整校對應確認 warning 為 null、review 為數字，再比對 EPUB 雜湊值和 proof.json 的 issues 及 coverage。
