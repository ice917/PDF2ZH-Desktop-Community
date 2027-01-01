"""MinerU OCR subprocess. Input coordinates and output polygons are image pixels."""
import json
from pathlib import Path
import sys

import numpy as np
from PIL import Image
from mineru.model.ocr.pp_ocr_v6_onnx import PPOCRv6ONNX
from mineru.model.runtime.device_state import model_device_scope
from mineru.model.runtime.device_types import OnnxSelection, RuntimeDevice


def main(image_path, output_path, model_dir):
    with Image.open(image_path) as image:
        if image.width * image.height > 24_000_000:
            raise ValueError('图像过大，请先裁出要翻译的区域')
        rgb = np.asarray(image.convert('RGB'))
    with model_device_scope(RuntimeDevice(OnnxSelection())):
        reader = PPOCRv6ONNX(
            str(model_dir / 'ch_PP-OCRv6_tiny_det_infer.onnx'),
            str(model_dir / 'ch_PP-OCRv6_small_rec_infer.onnx'),
            device='cpu', enable_merge_det_boxes=False, intra_op_num_threads=3,
        )
        rows = reader.ocr(rgb[:, :, ::-1].copy())[0] or []
    result = [{'polygon': box, 'source': text, 'score': float(score)}
              for box, (text, score) in rows if text.strip()]
    output_path.write_text(json.dumps(result, ensure_ascii=False), encoding='utf-8')


if __name__ == '__main__':
    main(*(Path(arg) for arg in sys.argv[1:]))
