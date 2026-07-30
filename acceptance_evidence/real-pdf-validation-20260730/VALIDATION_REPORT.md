# 真实 PDF 独立验收报告（2026-07-30）

## 结论

状态：**PASS WITH LIMITATIONS**

项目已在真实的 1,232 页 PDF 上完成整书转换。最终 EPUB 逐页保留原始页面视觉，
包含 1,232 个页面文档和 1,232 张页面图像；可用的嵌入文字被复用，缺失或不合格的
文字层由本地 Tesseract OCR 补充。内部合同和 EPUBCheck 5.3.0 均通过。

OCR 文字层可用于选取、辅助阅读和一般搜索，但不是人工逐字校订文本，不应直接用于
精确引文、学术引用、人名/日期索引或脚注重排。

## 基线与产物

- 源码验收基线 commit：`8584c5afd080c91422c4022fc0c4a3796ef841bf`
- 测试 PDF：45,802,070 bytes，1,232 页，SHA-256
  `A918F84664DD7B3379CDF952D629C3F5DFFA8D5E2F498DACFB53BDE7A6341FDB`
- 安全交接 ZIP：45,317,619 bytes，SHA-256
  `F0D9436395B13EFBCA13DB12EE7277FBBE6E81058418A05FA58DD9EAD2253DB8`
- ChatGPT Pro 项目 ZIP：212,051 bytes，SHA-256
  `4B83DAF2A538A30860AF81C1CA3AA72DDF73541BF5BD621533DF2A0186498BA2`
- LLM OCR 视觉复核 ZIP：2,204,648 bytes，SHA-256
  `ECAADAA8D1D87A4281166AE99B5D1813FD064FF57681168B582656277CB6ACCA`
- OCR 校验修正上下文 ZIP：12,783 bytes，SHA-256
  `B25EA9D2E5923A30E1756886E48E756EC638C874D5F7AE6F83CF07DDD3DA138C`
- 最终整书 EPUB：310,939,446 bytes，SHA-256
  `F286C9BFA051BD01434DDC2CCA96B36193E330A5FB39D56FD8F70202031919A3`
- 最终 QA JSON：3,774,233 bytes，SHA-256
  `E2217F85B8A42F103DC5671CBCAB30625C1121729AA5F515F412732256A895F6`

## 整书转换结果

- 选择文字源：embedded 1,204 页、OCR 1 页、无文字 27 页。
- 27 个无文字页中，26 页经视觉检查为空白页。
- 第 638 页为红色分册封面，图像完整保留；Tesseract 默认版面模式没有返回可靠坐标词。
  额外尝试 PSM 6/11 与 600 DPI 后只得到不完整或更差的文本，因此没有把垃圾文字伪装成
  成功 OCR。
- 图像策略：复用 PDF 内嵌整页图像 47 页，重新渲染 1,185 页。
- EPUB 内含 46,991 个坐标文字 span、2,469 个 ZIP 成员。
- 内部合同：valid，0 errors；27 个无文字 span 的页面被明确列为 warning。
- EPUBCheck 5.3.0：0 fatal / 0 error / 0 warning / 0 info。

## 排版与插图验收

固定版式 EPUB 以原 PDF 页面图像为视觉底层，坐标文字层透明覆盖，因此不会重排原书。
抽样页 `1, 3, 13, 269, 400, 638, 794, 800, 1000, 1120, 1227, 1232` 已把 EPUB 页面
图像与独立 PDF 重渲染逐像素比较。最大平均像素差为 255 量程的 1.018476%（第 269 页，
来自 JPEG 重编码），未发现裁切、偏移或插图丢失。联系表见
`full-book-sampled-comparison.png`，机器结果见 `full-book-visual-comparison.json`。

## OCR 准确性与 LLM 复核

强制 OCR 抽样页为 `13, 100, 400, 800, 1000`。最终 EPUB OCR 与 PDF 既有文字层的
NFKC/字母数字归一化 Levenshtein 加权相似度为 92.8%（CER 7.2%）。该指标比较的是两个
独立 OCR 层，不是人工真值。

ChatGPT Pro 逐页对照原页图像后给出 92%–95% 的视觉抽样估计，并判定
`PASS WITH LIMITATIONS`。主要问题包括：

- 第 100 页脚注编号、作者及档案来源严重失真；
- 第 400 页一段调粮文字被 Latin 噪声替代；
- 第 800 页一整段赴台叙事被 Latin 噪声替代；
- 人名、政治事件名、年份、页眉页脚仍有会影响精确搜索的错字；
- 汉字间空格可能影响部分阅读器的连续词组搜索。

对话：

- 项目设计与首轮修正：https://chatgpt.com/c/6a6a4124-67d8-83ec-8be7-b34bd6e76160
- OCR 视觉验收与校验修正：https://chatgpt.com/c/6a6b12a2-b714-83ec-995d-92242e23931a

## 验出的缺陷与修正

首轮程序把五个强制 OCR 页全部评为 `ocr_score=1.0` 且无 anomaly，但 LLM 视觉复核发现
第 100、400、800 页存在明显语义损坏。根因有两点：

1. 质量规则没有识别 CJK 正文中的低置信 Latin OCR 噪声；
2. LLM 复核只发送已有规则异常的页，导致“规则漏检但实际有错”的 OCR 页完全不送审。

修正后：

- CJK 主导、长度足够的 OCR 页若出现至少三个低置信纯 Latin 词，会增加
  `suspicious_latin_ocr_noise`，但不直接判为 severe；
- LLM 页面选择采用两阶段策略：先发送有实际规则异常的页，再用剩余额度补充抽审干净
  OCR 页；按页去重并严格遵守 `llm_max_pages`；
- 仍只发送短 snippet，不发送图片、整页、文件或凭据，不自动修改 EPUB；
- 增加异常优先、干净 OCR 补审、干净 embedded 排除、去重/上限、噪声命中及正常
  `Jay Taylor / OXFORD` 不误报的单元测试。

修正后的五页真实 OCR 再跑结果：第 100、400、800 页均命中
`suspicious_latin_ocr_noise`；第 13、1000 页会通过第二阶段进入 LLM 补充抽审。

## 独立门禁

- Python 3.12.13 / Tesseract 5.4.0 / `chi_tra+eng`
- pytest（包含真实 Tesseract image-only PDF E2E）：40 passed
- 覆盖率抽查：总覆盖率 71%
- compileall：pass
- 仓库 quality gate：44 files，0 findings
- Ruff：pass
- Black check：pass
- Mypy：pass
- 修正后的五页真实 OCR 转换：pass
- 最终 1,232 页整书转换：pass
- 内部 EPUB 合同：pass
- EPUBCheck 5.3.0：pass，零消息

## 未验证或保留风险

- 没有把 OCR 称为人工真值；精确引文仍需回看页面图像。
- 未对所有 EPUB 阅读器逐一做 CJK 连续词组搜索兼容测试。
- 本次没有部署、数据库迁移、线上配置修改或真实用户数据操作。
