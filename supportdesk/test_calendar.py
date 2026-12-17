from datetime import datetime, timezone
from decimal import Decimal
from unittest import TestCase
from .calendar import business_due, outcome, sla_percent, PKT

class CalendarTests(TestCase):
    def test_weekend_holiday(self):
        start=datetime(2026,12,18,16,30,tzinfo=PKT) # Friday
        end=business_due(start,90,[0,1,2,3,4],9*60,17*60,["2026-12-21"])
        self.assertEqual(end,datetime(2026,12,22,10,0,tzinfo=PKT))
    def test_outside_hours(self):
        start=datetime(2026,12,17,7,30,tzinfo=PKT)
        self.assertEqual(business_due(start,40,[3],540,1020,[]),
                         datetime(2026,12,17,9,40,tzinfo=PKT))
    def test_invalid(self):
        with self.assertRaises(ValueError):
            business_due(datetime.now(timezone.utc),1,[],540,1020,[])
        with self.assertRaises(ValueError):
            business_due(datetime.now(),1,[0],540,1020,[])
        with self.assertRaises(ValueError):
            business_due(datetime.now(timezone.utc),1,[0],1020,540,[])
    def test_boundary_and_null(self):
        from datetime import timedelta
        at=datetime.now(timezone.utc)
        self.assertEqual(outcome(at,at,at),"met")
        self.assertEqual(outcome(at,None,at),"pending")
        self.assertEqual(outcome(at,None,at+timedelta(seconds=1)),"breached")
        self.assertIsNone(sla_percent(0,0))
        self.assertEqual(sla_percent(2,1),Decimal("66.67"))
