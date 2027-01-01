# 中文校對基準

這份基準衡量引擎是否該建議採用某個候選字，預設比較 `cpu`、`tiny4` 和 `tiny6`，另可選 `auto` 和 `hybrid`。`gold.jsonl` 有 200 句由 Claude Opus 5.6 編寫並標註的中文合成例句，100 句有錯，100 句無誤。沒有使用書稿、OCR 輸出或任何私人資料。句中的現代人名均為虛構，歷史人物與地名僅供測試專有名詞。

| 類別 | 筆數 | 內容 |
| --- | ---: | --- |
| `visual` | 44 | 形近字，同一組字在不同語境中各有一句對、一句錯 |
| `simplified` | 30 | 混入的簡體字，以及里／裡、后／後、干／乾等須看語境的字 |
| `name` | 28 | 人名與地名，可由前後文重複出現或常識判斷 |
| `missing` | 28 | 漏字，以及不該插入的字，含句首和句末 |
| `punctuation` | 24 | 標點誤認、遺漏與多餘的標點 |
| `idiom_classical` | 24 | 成語、罕用字與文言句 |
| `context` | 22 | 含換行的多句段落，混有對話、數字、英文及基本平面以外的漢字 |

每一類的對錯各半。

## 保留集

`holdout.jsonl` 有 104 句，由 Claude Opus 5.6 另行編寫，52 句有錯，52 句無誤，每一類同樣對錯各半。全部是合成例句，不含書稿、真實 OCR 輸出或私人資料。編寫時沒有參考任何模型的預測結果。

| 類別 | 筆數 | 內容 |
| --- | ---: | --- |
| `traditional` | 16 | 繁體句中的形近字 |
| `simplified_text` | 16 | 全句為簡體的形近字 |
| `script` | 16 | 繁簡混雜，含松／鬆、籤／簽等須看語境的字 |
| `name` | 16 | 人名、地名與作品名 |
| `missing` | 16 | 漏字，以及不該插入的字，含句首和句末 |
| `punctuation` | 16 | 標點誤認、遺漏與多餘的標點，含簡體引號 |
| `passage` | 8 | 含換行的多句段落，兩題位於第 160 字之後 |

測試會確認它與 `gold.jsonl` 沒有相同編號、沒有連續八字相同的片段，漢字的混淆組合也不重複。標點種類少，組合無法避免重複。

請先用 `gold.jsonl` 定案，再用保留集評分。若依保留集的結果調整門檻或規則，它就不再獨立，需要另寫一份。

## 執行

需要 Python 3.10 以上，只用標準函式庫，不連網也不寫檔。

```sh
python3 -B native/benchmark/run.py /path/to/ocr2epub-engine
python3 -B native/benchmark/run.py /path/to/ocr2epub-engine --modes cpu,tiny4 --json
python3 -B native/benchmark/run.py /path/to/ocr2epub-engine --gold native/benchmark/holdout.jsonl --modes auto,tiny6,hybrid
python3 -B native/benchmark/test_run.py
```

`--json` 另列出誤報與漏報的編號。`--gold` 可換用其他資料集，`--timeout` 設定每種模式的秒數上限，預設 600。單一模式失敗時會繼續跑其餘模式，最後以狀態碼 1 結束。資料集或參數有誤則為 2。

## 資料格式

每行一個 JSON 物件，欄位固定為以下七個。

| 欄位 | 說明 |
| --- | --- |
| `id` | 不重複的編號，不透露答案 |
| `category` | 類別 |
| `text` | 印出的文字 |
| `offset` | 從 0 起算的 Unicode 純量位置，不是位元組或 UTF-16 單位，換行也計入 |
| `candidate` | 一個候選字 |
| `gold` | 正解，等於印出的字或 `candidate` |
| `gap` | `true` 表示候選字要插在 `offset` 之前，此時印出的字視為空字串 |

`gold` 等於 `candidate` 表示應該建議。印出的文字本身通順時一律視為無誤，即使候選字也說得通，例如「沒有電」與「沒有電力」。

## 引擎協定

每種模式啟動一次 `engine --benchmark`，以環境變數 `OCR2EPUB_ACCEL` 指定模式，其餘環境變數原樣傳入。標準輸入是一行 `{"cases": [...]}`，換行後結束。引擎在標準輸出印出一行結果，執行程式取最後一行 JSON 物件。

```json
{"results": [true, false], "elapsed_ms": 12.5, "model": "model name"}
```

`results` 與輸入同序等長，`true` 表示建議採用候選字。

引擎另可回傳 `backend` 和 `review`，`--json` 會照樣列出。`hybrid` 必須回傳 `"backend": "hybrid"`，否則該模式視為失敗，以免舊版引擎改用其他後端卻被當成混合模式。

## 指標

- precision 是建議中正確的比例，recall 是錯字中被找出的比例，F1 是兩者的調和平均。FP 是對無誤文字提出建議的次數。分母為零時顯示 `-`，JSON 為 `null`。
- cases/s 以引擎回報的 `elapsed_ms` 計算。whole process 是執行程式量到的全程時間，含啟動程序。
- 全部回答 `true` 也能得到 50% precision、100% recall 和 66.7% F1。應同時查看誤報和漏報。

## 限制

- 對錯各半是為了看清兩種失誤，不是真實比例。實際書稿的錯字少得多，書稿上的 precision 可能更低。
- `gold.jsonl` 每類只有 11 至 22 個錯例，差一題 recall 就變動約 5 至 9 個百分點。保留集每類只有 4 或 8 個錯例，差一題就變動 12.5 至 25 個百分點，應以整體分數為主。小幅差距不能說明哪個模型較好。
- 例句與答案由同一模型撰寫，未經人類獨立複核。錯誤是依形近字設計，並非從真實 OCR 統計而來。
- 每題只問一個指定位置和一個候選字，不衡量引擎能否自行找到錯處或提出候選字。
- 執行程式只傳送 text、offset、candidate、gap，答案和分類留在評測端。
- 若用這份資料調整門檻，分數就不再獨立。請另備調校資料。
- `gold.jsonl` 有 24 題、保留集有 16 題標點的候選字不是漢字。只處理漢字的引擎會在這一類全部回答 `false`，比較時請分開看。
- 「簣」和「闐」不在 `bert-base-chinese` 的詞表內，使用該詞表預測的引擎無法建議這兩個字。其中「簣」是錯例，recall 因此少一題。其他模型若改用不同詞表，須另行核對。
- 保留集的用字尚未逐一核對模型詞表。若有候選字不在詞表內，該題錯例必定漏報。
- `gold.jsonl` 最長的文字只有 75 字，不涵蓋 160 字視窗的邊界。保留集只有兩題超過一個視窗。兩份都不涵蓋直排或整頁雜訊。
- 每次呼叫每種模式只跑一次。首次載入、溫度和其他程序都會影響速度，比較時請重複執行。本版引擎的 `elapsed_ms` 不含模型載入。
- 引擎遇到不認得的模式名稱會改用預設後端，請核對輸出的 `model` 是否符合預期。

## 使用真實頁面量測速度

```sh
python3 -B native/benchmark/run.py /path/to/ocr2epub-engine --modes auto,tiny4,tiny6 --json
python3 -B native/benchmark/pages.py /path/to/ocr2epub-engine /path/to/pages.json --select 1 2 3 --runs 3
python3 -B native/benchmark/pages.py /path/to/ocr2epub-engine /path/to/pages.json --modes auto,tiny6,hybrid
```

`auto` 走平台預設的 12 層模型，`cpu` 使用標準 12 層 CPU 路徑。`hybrid` 先用 6 層模型看全文，再用 12 層模型複查不確定與 OCR 判讀不一致的位置，並抽查其他位置。合成例句會用候選字模擬第二次 OCR 結果，透過實際差異對齊與報告邏輯評分。只有位置與候選字都正確且訊號為 ocr_agrees 或 possible_gap 才算建議。輸出不修改文字。

`pages.py` 不指定 `--select` 時使用全部頁面，輸入是轉換後的頁碼及文字陣列。測速在本機執行，不輸出文字。`--modes` 預設 `auto,tiny4,tiny6`。每輪輪替各模式的次序，各自開啟新程序，固定批次 1，不讀寫評分快取。`seconds` 只計算頁面評分，`wall_seconds` 包含程序啟動和載入模型。兩者均不含產生 OCR 讀法與 EPUB 輸出。

預設只傳正文，`hybrid` 會執行 6 層初篩和 12 層抽查。可加上 `--readings /path/to/readings.json` 一併量測讀法對齊及爭議複查。JSON 物件以頁碼字串為鍵，各頁依序放入 Vision 288、Tesseract 300、Tesseract 400 和 Vision 360 的四段文字，例如 `{"1":["甲乙","甲乙","甲丙","甲乙"]}`。請將真實書頁輸入保留在本機。`with_readings` 標記是否提供讀法，`review` 列出複查與抽查次數。

## 固定原頁標註

`transcripts.py` 衡量實際輸出，與模型建議測試分開。用人工核過的原頁文字建立本機 JSON。取同一次轉換的 `textHash`，在 `spans` 逐筆記錄頁碼 `page`、原文 Unicode 字元起點 `start`（從 0 開始）、不含結尾的 `end` 及標準文字 `gold`。例如原文只有「天氣晴期」，可把末字標為 `{"page":1,"start":3,"end":4,"gold":"朗"}`。使用 `pages.json` 的原始位置，含換行與空白，禁止區間重疊。私人書稿與答案留在倉庫之外。

```sh
python3 -B native/benchmark/transcripts.py OUTPUT_DIR REFERENCE.json
python3 -B -m unittest discover -s native/benchmark
```

先看掃描頁抄寫，再固定原文區間，評估校正版時不得重選區間。程式核對文字雜湊和逐字修改紀錄，對每段分別去除空白，保留標點與繁簡差異。字元錯誤率為各段 Levenshtein 距離總和除以標準字元總數。只有單一字元對單一字元的標註才計入誤改率與漏改率。誤改率分母為這些位置上實際採用的修改數，漏改率分母為這些位置原先的錯字數，分母為零時回傳 null。outOfScopeEdits 顯示落在所有標註區間以外的修改數。若挑選校對候選再標註，結果只代表這些候選。需另外抽取未用於調整的連續段落，才可評估一般文字。
