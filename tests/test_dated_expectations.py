import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import patch
from price_expectation import (
    _dated_report_rows, _saved_forecast_rows, _merge_retained_reports,
    _consensus_event, _amount_for_fuel, _effective_date, scan_price_expectation,
)

NOW = datetime(2026, 12, 21, 13, 23, tzinfo=timezone.utc)
def report(domain, published, status='up', date='2026-12-22'):
    return {'domain':domain, 'fuel_key':'diesel', 'status':status, 'amount':3.15,
            'url':'https://'+domain+'/article', 'published_at':published,
            'effective_date':date,'valid_until':'2026-12-23T00:00:00+03:00'}

class DatedForecastTests(unittest.TestCase):
    def setUp(self):
        self.records = [report('ekoturk.com','2026-12-19T09:34:00+00:00'),
                        report('sozcu.com.tr','2026-12-20T05:15:00+00:00')]
    def test_keep_dated_news_beyond_48h(self):
        rows = _dated_report_rows(self.records, NOW, reviewed=True)
        self.assertEqual(len(rows),2)
        item,_ = _consensus_event(rows)
        self.assertEqual(item['amount'],3.15)
        self.assertEqual(item['effective_date'],'2026-12-22')
    def test_expired_evidence_not_used(self):
        self.assertEqual(_dated_report_rows(self.records, NOW+timedelta(days=2), reviewed=True),[])
    def test_single_source_still_not_enough(self):
        item,_ = _consensus_event(_dated_report_rows(self.records[:1], NOW, reviewed=True))
        self.assertIsNone(item)
    def test_mismatched_publisher_rejected(self):
        self.records[0]['url']='https://unknown.example/article'
        self.assertEqual(len(_dated_report_rows(self.records,NOW,reviewed=True)),1)
    def test_saved_source_evidence_retained(self):
        merged,_ = _consensus_event(_dated_report_rows(self.records,NOW,reviewed=True))
        saved={'items':[dict(merged, fuel_key='diesel')]}
        rows = _saved_forecast_rows(saved,NOW)
        self.assertEqual(len(rows),2)
    def test_newer_cancellation_blocks_retained_up(self):
        cancel = dict(_dated_report_rows(self.records,NOW,reviewed=True)[0], status='cancel_up', published=NOW)
        rows = _merge_retained_reports([cancel],_dated_report_rows(self.records,NOW,reviewed=True))
        self.assertEqual(rows,[cancel])
        self.assertIsNone(_consensus_event(rows)[0])
    def test_compound_turkish_amount(self):
        self.assertAlmostEqual(_amount_for_fuel('Motorine 3 lira 15 kuruş zam bekleniyor','diesel'),3.15)
    def test_effective_date_not_publication_date(self):
        self.assertEqual(_effective_date("Motorine 22 Aralık Salı gününden itibaren 3,15 TL zam bekleniyor",NOW),'2026-12-22')

if __name__=='__main__':
    unittest.main()
