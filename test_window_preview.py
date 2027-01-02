"""Privacy contract. Accessing any undeclared field below fails the test."""
from types import SimpleNamespace as View
import unittest
from window_preview import summary


class TestSummary(unittest.TestCase):
    def test_private_tabs_read_no_fields(self):
        for tab in (2,3,4,5,6):
            self.assertIsNone(summary(View(focus_text=""),tab)[1])

    def test_bili_privacy(self):
        for mode in (1,2,3):
            self.assertIsNone(summary(View(bili_mode=mode),1)[1])
        for field in ("bili_search_open","bili_login_open","bili_loading"):
            ui=View(bili_mode=0,bili_search_open=False,bili_login_open=False,bili_loading=False)
            setattr(ui,field,True)
            self.assertIsNone(summary(ui,1)[1])

    def test_bili_public_cover_reused(self):
        image=object()
        a=View(bili_mode=0,bili_search_open=False,bili_login_open=False,bili_loading=False,
               b0=View(has_cover=True,cover=image))
        self.assertIs(summary(a,1)[1],image)

    def test_douyin_private(self):
        for field in ("dy_input","dy_favs","dy_loading"):
            ui=View(dy_input=False,dy_favs=False,dy_loading=False)
            setattr(ui,field,True)
            self.assertIsNone(summary(ui,8)[1])

    def test_douyin_public(self):
        image=object()
        model=View(row_count=lambda:1,row_data=lambda n: View(has_cover=True,cover=image))
        ui=View(dy_input=False,dy_favs=False,dy_loading=False,dy_list=model)
        self.assertIs(summary(ui,8)[1],image)

    def test_summary_fields(self):
        self.assertIn("68%",summary(View(cpu_pct=.68,mem_pct=.33),0)[0])
        self.assertIn("蓝牙",summary(View(),4,1)[0])

