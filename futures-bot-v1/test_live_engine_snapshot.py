import unittest
from unittest.mock import patch
import live_engine


class LiveEngineSnapshotTests(unittest.TestCase):
    def test_live_snapshot_exposes_saved_per_entry_margin(self):
        state=live_engine.blank()
        with (
            patch.object(live_engine,"load",return_value=state),
            patch.object(live_engine.live_control,"read",return_value={"enabled":False,"revision":1}),
            patch.object(live_engine,"read_control",return_value={"leverage":30}),
            patch.object(live_engine.live_settings,"read",return_value={"margin_usdc":5.0}),
            patch("wallet_view.public_wallet",return_value={"status":"ok","assets":{}}),
        ):
            result=live_engine.snapshot(
                {"running":True,"error":None,"wallet":None,"preflight":{}},
                {}
            )
        self.assertEqual(result["liveSizing"],{"margin_usdc":5.0})
        self.assertEqual(result["leverageConfigured"],30)
        self.assertEqual(result["exitMode"],"TP_ONLY_NO_SL")


if __name__=="__main__":
    unittest.main()
