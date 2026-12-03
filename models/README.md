# OCR models (included)

The three Workshop RapidOCR 3.9.2 models are in this folder and mounted read-only at `/models`:

| file | SHA-256 |
|---|---|
| `en_PP-OCRv3_det_mobile.onnx` | ea07c15d38ac40cd69da3c493444ec75b44ff23840553ff8ba102c1219ed39c2 |
| `en_PP-OCRv5_rec_mobile.onnx` | c3461add59bb4323ecba96a492ab75e06dda42467c9e3d0c18db5d1d21924be8 |
| `ch_ppocr_mobile_v2.0_cls_mobile.onnx` | e47acedf663230f8863ff1ab0e64dd2d82b838fceb5957146dab185a89d6215c |

The app checks every hash at start-up. If a file is missing or different it falls back to the models
packaged with RapidOCR and reports `DEV-FALLBACK` instead of silently using something else.
(Total about 11 MB, small enough to keep in git.)
