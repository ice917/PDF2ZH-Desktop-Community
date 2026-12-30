import sys
import unittest
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'core/tools'))
import desktop_routes as routes
import seg_import
import paper_rules as rules
import translate_batch as batch


class ProtectedProse(unittest.TestCase):
    def test_variable_not_everyday_word(self):
        text='The loop counts iterations. End the loop now.'
        flat=rules.compact(text)
        rows=rules.identifier_ranges(text,(flat,[(flat.index('loop'),'loop')]))
        self.assertEqual(rows,[(4,8,'loop')])
        mask,table=batch.protect(text,False,rows)
        self.assertEqual(mask.count('loop'),1)
        self.assertEqual(batch.restore(mask,table),(text,[]))
        self.assertTrue(rules.identifier_errors({1:rows},{1:'循环'}))
        self.assertFalse(rules.identifier_errors({1:rows},{1:'变量loop'}))

    def test_page_and_formula_fences(self):
        src='[[F_001]] [[F_002]][[PG]][[F_003]]'
        rows=[(0,1,'x'),(2,3,'y')]
        table=[('[[F_001]]','x'),('[[F_002]]','y'),('[[F_003]]','1e−4')]
        moved='[[F_002]] [[F_001]][[PG]][[F_003]]'
        self.assertFalse(batch.marker_issue(src,moved,table,rows))
        self.assertEqual(routes.checked_markers(src,moved,table,rows),moved)
        self.assertTrue(batch.marker_issue(src,moved,table))
        for bad in [src.replace('[[PG]]',''),src+'[[F_001]]',
                    '[[F_001]][[PG]][[F_002]][[F_003]]']:
            self.assertTrue(batch.marker_issue(src,bad,table,rows))
            with self.assertRaises(routes.MarkerError):
                routes.checked_markers(src,bad,table,rows)

    def test_term_offset(self):
        source='pressure and xTilde'
        mask,table,terms=routes.prepare(source,[dict(known=True,start=0,end=8,targets=['压力'])],
                                        [(13,19,'xTilde')])
        self.assertNotIn('xTilde',mask)
        raw,missing=batch.restore(mask,table)
        self.assertFalse(missing)
        for k,v in terms.items():raw=raw.replace(k,v)
        self.assertEqual(raw,'压力 and xTilde')

    def test_detached_opener(self):
        page={'vars':{'1':'(','2':')'},'segs':[{'raw':'{v1}'},{'raw':'etai{v2} and'}]}
        self.assertTrue(seg_import.detached_opener(page,1,'（etai）和'))
        self.assertFalse(seg_import.detached_opener(page,1,'（etae）和'))
        self.assertFalse(seg_import.detached_opener(page,1,'etai）和'))
        page['vars']['1']='Q('
        self.assertFalse(seg_import.detached_opener(page,1,'（etai）和'))

    def test_sentence_stop_outside_variable(self):
        import verify
        src={1:'At loop =1. Compute SET2.'}
        self.assertFalse(verify.v2_symbols(src,{1:'在 loop =1 时计算 SET2。'}))
        for bad in ('loop =1.5 时计算 SET2','loop =10 时计算 SET2','loop =1 时计算 SET21'):
            self.assertTrue(verify.v2_symbols(src,{1:bad}))
        masked,table=batch.protect('Value =1.25. Use SET2.')
        self.assertEqual([v for _,v in table],['=1.25','SET2'])
        self.assertEqual(batch.restore(masked,table),('Value =1.25. Use SET2.',[]))

    def test_reference_stops(self):
        for source,token,target in [('Eq{v1}', '.4).', '（Eq.4）。'),('Eq{v1}', '.23),', '(Eq.23)，'),('Sect{v1}', '.3.2.', '第3.2节')]:
            result=seg_import.anchor_for_pdf(target,source,{'1':token})
            self.assertEqual(result[:2],(target,[]))
        self.assertTrue(seg_import.anchor_for_pdf('（Eq.5）','Eq{v1}',{'1':'.4).'})[1])
