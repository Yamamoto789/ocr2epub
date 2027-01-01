# 離線校對模型

這兩個實驗模型來自 UER 中文 RoBERTa。保留預訓練參數，使用原始 Flax 資料和本地轉換工具，無需載入 Python pickle。模型沒有使用書稿微調。校對用的遮罩位置、單字複查、門檻和快取在 Rust 端實作。

- [4 層、512 維、8 頭](https://huggingface.co/uer/chinese_roberta_L-4_H-512/tree/f22b50972cc3cf472c6cdfdd71ca2635dfbd434c)
- [6 層、768 維、12 頭](https://huggingface.co/uer/chinese_roberta_L-6_H-768/tree/e6dae13fcd4eece031be29472ad85c9b7a95625c)

兩者原始 vocab.txt 的 SHA-256 都是 `45bbac6b341c319adc98a532532882e91a9cefc0329aa57bac9ae761c27b291c`，可與桌面版 BERT 共用。轉換時輸入嵌入和輸出投影共用逐詞量化的 INT8 權重，注意力使用 ONNX Runtime QAttention。只投影指定的遮罩位置。整個圖使用動態批次和長度。輸入需包含 input_ids、token_type_ids、attention_mask 和 masked_positions。

## 從專案根目錄重建

下列指令適用於已啟用的 Python 3.12 虛擬環境。僅建置需要 Python。先下載固定版本，之後可完全離線重建。輸出位置若已有檔案，工具會拒絕覆寫。兩份模型卡都未明列權重的再散布授權，這裡僅用於本機測試。公開發佈前需另行確認。

```sh
python -m pip install numpy==1.26.4 msgpack==1.2.4 onnx==1.19.1 ml_dtypes==0.5.3
mkdir -p .models/sources
curl -fL https://huggingface.co/uer/chinese_roberta_L-4_H-512/resolve/f22b50972cc3cf472c6cdfdd71ca2635dfbd434c/flax_model.msgpack -o .models/sources/uer4.msgpack
curl -fL https://huggingface.co/uer/chinese_roberta_L-6_H-768/resolve/e6dae13fcd4eece031be29472ad85c9b7a95625c/flax_model.msgpack -o .models/sources/uer6.msgpack
python native/models/export_uer.py 4 .models/sources/uer4.msgpack .models/uer4/model.onnx
python native/models/export_uer.py 6 .models/sources/uer6.msgpack .models/uer6/model.onnx
```

轉換工具依上游 SHA-256 驗證輸入。Rust 載入前核對詞表和下列輸出 SHA-256，缺檔或內容不符會停止該次評分。原始與轉換後的權重均不放入 Git。

```text
6bb2054aaf4b8f5fa45da562a356f03047ca02f51686be4061b80d52078e61d8  .models/uer4/model.onnx
270fe5cd6a3189d76f62bfddeb525ab770fd14f3bdf667c3fc9e06bc329e0e0b  .models/uer6/model.onnx
```
