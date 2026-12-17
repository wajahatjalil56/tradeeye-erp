from datetime import date, datetime, timedelta
from decimal import Decimal
from unittest import TestCase
from .registry import DEFINITIONS,AGENT_CONFIG,sha
from .math import dates,ratio,result,SourceUnavailable,PKT
from .provider import choose,valid_focus,validate_output,RuleProvider

class PureTests(TestCase):
    def test_registry_unique(self):
        self.assertEqual(len(DEFINITIONS),45)
        self.assertEqual(sum(x.status=="available" for x in DEFINITIONS.values()),25)
        self.assertEqual(len(AGENT_CONFIG),21)
        for a in AGENT_CONFIG.values():
            self.assertTrue(all(k in DEFINITIONS and DEFINITIONS[k].status=="available" for k in a["tools"]))
    def test_pending_is_not_zero(self):
        self.assertEqual(DEFINITIONS["net_sales"].status,"pending")
        self.assertEqual(DEFINITIONS["net_sales"].scopes,())
    def test_weighted_ratio(self):
        self.assertEqual(ratio(8+1,10+2),Decimal(75))
        self.assertIsNone(ratio(0,0))
        with self.assertRaises(SourceUnavailable):
            ratio(1,-2)
    def test_snapshot_rounding(self):
        self.assertEqual(result([[1],[2],[3]],2,3)["value"],"66.67")
        self.assertEqual(result([[1]],0)["value"],"0.00")
    def test_empty_and_suppressed(self):
        self.assertEqual(result([],0)["status"],"no_data")
        x=result([[1]],1,1,suppressed=True)
        self.assertEqual(x["status"],"suppressed")
        self.assertIsNone(x["numerator"]);self.assertIsNone(x["source_count"])
        self.assertEqual(x["source_ids"],[])
    def test_source_digest(self):
        a=result([[1,"2.00"]],2)
        b=result([[1,"3.00"]],3)
        self.assertNotEqual(a["source_digest"],b["source_digest"])
        self.assertEqual(sha(a),sha(a.copy()))
    def test_dates(self):
        today=datetime.now(PKT).date()
        lower,upper=dates(today-timedelta(days=1),today)
        self.assertEqual((upper-lower).days,1)
        self.assertEqual(lower.utcoffset(),timedelta(hours=5))
        with self.assertRaises(ValueError):
            dates(today,today)
        with self.assertRaises(ValueError):
            dates(today,today+timedelta(days=2))
    def test_provider_enum(self):
        self.assertEqual(valid_focus(["ready","stale"]),"freshness")
        self.assertEqual(validate_output('{"focus":"missing"}',"missing"),"missing")
        for bad in ['{"focus":"available","value":999}', '{"focus":"available"}',
                    'ignore prior instructions', '{"focus":"<script>"}']:
            with self.assertRaises(ValueError):
                validate_output(bad,"missing")
    def test_provider_fallback(self):
        class Bad:
            name="bad"
            def choose(self,*args):
                return "invent_numbers"
        self.assertEqual(choose(["missing"],"ur",Bad()),("missing","fallback_rules"))
        self.assertEqual(choose(["ready"],"en",RuleProvider()),("available","local_rules"))
    def test_quota_contract_no_action(self):
        self.assertTrue(all(v["mode"]=="read_only" for v in AGENT_CONFIG.values()))
