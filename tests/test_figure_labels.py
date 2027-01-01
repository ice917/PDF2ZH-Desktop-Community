import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'app'))
from figure_labels import label_status, read_translations, validate_translation, Label


class FigureLabels(unittest.TestCase):
    def test_acronyms_and_subscript(self):
        self.assertEqual(validate_translation('Use LLm and co2', '使用 LLm 和 co2'), '使用 LLm 和 co2')
        self.assertFalse(label_status('Control CO₂ concentration', .99))
        self.assertEqual(validate_translation('Control CO₂ concentration', '控制 CO₂ 浓度'), '控制 CO₂ 浓度')
        for text in ('使用 LLM 和 co2', '使用 LLm 和 CO2', '使用 LLm 和 co2 5', '使用 LLm'):
            with self.subTest(text=text), self.assertRaises(ValueError):
                validate_translation('Use LLm and co2', text)
        with self.assertRaises(ValueError):
            validate_translation('Control CO₂ concentration', '控制 CO2 浓度')

    def test_chart_axis_units_and_english_possessives(self):
        self.assertFalse(label_status('Electric current(A)', .99))
        self.assertEqual(validate_translation('Electric current(A)', '电流（A）'), '电流（A）')
        self.assertFalse(label_status('Torque(Nm)', .99))
        self.assertEqual(validate_translation('Torque(Nm)', '力矩（Nm）'), '力矩（Nm）')
        self.assertEqual(validate_translation("Single Joint's Output Motion", '单关节输出运动'), '单关节输出运动')
        self.assertTrue(label_status('Obtain f(x)', .99))
        with self.assertRaises(ValueError):
            validate_translation('Electric current(A)', '电流（mA）')

    def test_protected_labels_and_partial_import(self):
        for original in ('LLM', 'F = 2x + 1', 'Obtain uout & V', 'Objective: min max u'):
            self.assertTrue(label_status(original, .99))
        self.assertTrue(label_status('Compute a result', .8))
        rows = [Label(1, [], 'Call MMA', .99, ''), Label(2, [], 'F=ma', .99, '公式')]
        self.assertEqual(read_translations('{"1":"调用 MMA"}', rows), {1:'调用 MMA'})
        with self.assertRaises(ValueError):
            read_translations('{"2":"计算公式"}', rows)
