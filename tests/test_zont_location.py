"""Public ZONT contract + supplied 25.4.10 client format. Fabricated coordinates only."""
import unittest
from datetime import datetime, timezone
from unittest.mock import AsyncMock, patch
from test_providers import clients, model


class ZontLocation(unittest.IsolatedAsyncioTestCase):
    now = 1800000000

    def fix(self, rows):
        return model.latest_zont_gps({"ok": True, "gps": rows}, self.now, 660)

    def test_exact_gnss_source_order_delta_and_time(self):
        rows = [[self.now - 30, 111.0, -22.0, 0, 0],
                [-20, 112.0, -23.0, 0, 0]]
        self.assertEqual(self.fix(rows), (self.now - 10, -23.0, 112.0))
        for bad in ([self.now, 23, 24, 0, 1], [self.now, 23, 24, 0, False],
                    [self.now, 23, 91, 0, 0], [self.now, 181, 24, 0, 0],
                    [self.now, True, 24, 0, 0], [self.now, float("nan"), 24, 0, 0],
                    [self.now + 1, 23, 24, 0, 0], [self.now - 661, 23, 24, 0, 0],
                    [-20, 23, 24, 0, 0], [self.now, 23, 24]):
            with self.subTest(bad=bad):
                self.assertIsNone(self.fix([bad]))
        self.assertIsNone(self.fix(rows + [[-1, 1, 2, 0, 1]])) # latest point comes from a cell
        self.assertIsNone(self.fix(rows + [[self.now-12, 1, 2, 0, 0]]))
        self.assertIsNone(self.fix(rows + [[self.now-10, 4, 5, 0, 0]]))

    async def test_authorized_normal_poll_isolates_battery_devices_and_receipts(self):
        clock=self.now
        received=[]
        c=clients.ZontClient(None, {"provider":"zont","_account":"synthetic"}, lambda k,s:received.append((k,s)))
        c.location_device_visible = lambda _key: True
        c._provider_polling=True
        ids=[11,22]
        modern={"devices":[{"id":i,"online":True} for i in ids]}
        legacy={"devices":[{"id":i,"devtype":"ZTC-700","io":{"guard-state":"disabled"}} for i in ids]}
        rows=[{"device_id":i,"ok":True,"ztc_state":{"voltage":[[clock-1,12.4]]}} for i in ids]
        points=[{"device_id":11,"ok":True,"gps":[[clock-20,123,-26,0,0]]},
                {"device_id":22,"ok":False}]
        k=c.device_key("11"); k2=c.device_key("22")
        async def run(clock, payload):
            c._request=AsyncMock(side_effect=[modern,legacy,{"responses":payload}])
            with patch.object(clients,"time",return_value=clock):
                rec=await c.refresh()
                c.publish(rec, fresh=getattr(c,"fresh_paths",None))
            self.assertEqual([x.args[1] for x in c._request.await_args_list],
                             ["widget/v3/devices","devices","load_data"])
            return c._request.await_args_list[-1].kwargs["json"]["requests"]
        req=await run(clock,rows+points)
        self.assertEqual([(x["device_id"],x["data_types"]) for x in req],
                         [(11,["ztc_state"]),(22,["ztc_state"]),(11,["gps"]),(22,["gps"])])
        self.assertEqual(c.device_states[k]["geo"],{"lat":-26,"lon":123})
        self.assertNotIn("geo",c.device_states[k2])
        self.assertEqual(c.device_states[k2]["accum_voltage"],12.4)
        stamp=datetime.fromtimestamp(clock-20,timezone.utc)
        self.assertEqual(c.field_measured_at[k]["geo.lat"],stamp)
        self.assertEqual(c.field_measured_at[k]["geo.lon"],stamp)
        receipt=c.field_observed_at[k]["geo.lat"]
        await run(clock+10,rows+points)
        self.assertEqual(c.field_observed_at[k]["geo.lat"],receipt)
        # Reversed/duplicate response identity cannot borrow another car's point.
        wrong=[dict(points[0],device_id=22),dict(points[0],device_id=11)]
        await run(clock+20,rows+wrong)
        self.assertNotIn("geo",c.device_states[k])
        self.assertNotIn("geo",c.device_states[k2])
        self.assertEqual(c.device_states[k]["accum_voltage"],12.4)
        # Same/stale old fix cannot be re-aged after an invalid reply.
        await run(clock+30,rows+points)
        self.assertNotIn("geo",c.device_states[k])
        points[0]["gps"]=[[clock+31,124,-27,0,0]]
        await run(clock+40,rows+points)
        self.assertEqual(c.device_states[k]["geo"],{"lat":-27,"lon":124})
        # A manual telemetry/config validation read requests no GPS history.
        c._provider_polling=False
        req=await run(clock+45,rows)
        self.assertTrue(all(x["data_types"]==["ztc_state"] for x in req))
        self.assertEqual(c.device_states[k]["geo"],{"lat":-27,"lon":124})
        self.assertEqual(c.field_measured_at[k]["geo.lat"].timestamp(),clock+31)
        await run(clock+700,rows)
        self.assertNotIn("geo",c.device_states[k])
        c._provider_polling = True
        c.location_device_visible = lambda key: key == k2
        req = await run(clock+710, rows+[points[1]])
        self.assertEqual([x["device_id"] for x in req if x["data_types"] == ["gps"]], [22])
        self.assertNotIn("geo", c.device_states[k])
