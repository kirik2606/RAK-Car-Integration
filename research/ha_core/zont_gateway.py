"""Offline selected synthetic car -> real HA entities -> pinned Gateway. No live calls."""
import json
import os
from datetime import datetime, timezone
from pathlib import Path
from time import time
from types import SimpleNamespace
from unittest import main
from unittest.mock import AsyncMock

from test_bound_car_projection import SourceProjection
from custom_components.rak_car.binary_sensor import RakCarBinarySensor
from custom_components.rak_car.const import BINARY_SENSOR_TYPES
from custom_components.rak_car.provider_clients import ZontClient


class Zont(SourceProjection):
    async def test_real_native_pair(self):
        client, key = self.external(ZontClient, "zont")
        client._provider_polling = True
        client.location_device_visible = self.coordinator.device_visible
        at = int(time())-65
        stages = []
        first, second = [at, 122.0, -31.0, 0, 0], [-60, 123.0, -32.0, 0, 0]
        for stage, source_id, rows, expected in (
                ("A", 17, [first], (-31, 122, at)),
                ("B", 17, [first, second], (-32, 123, at+60)),
                ("repeat_B", 17, [first, second], (-32, 123, at+60)),
                ("older_A", 17, [first], None),
                ("other_device", 22, [[at+61, 110.0, -25.0, 0, 0]], None),
                ("empty", 17, [], None),
                ("expired", 17, [[at-700, 110.0, -25.0, 0, 0]], None),
                ("invalid", 17, [[at+62, 181, 91, 0, 0]], None)):
            client._request = AsyncMock(side_effect=[
                {"devices":[{"id":17,"online":True}]},
                {"devices":[{"id":17,"devtype":"ZTC-Test","io":{}}]},
                {"responses":[{"device_id":17,"ok":True},
                              {"device_id":source_id,"ok":True,"gps":rows}]}])
            client.publish(await client.refresh())
            self.coordinator._flush(key)
            self.state(key)
            # Original harness models many coordinate/engine sensors but not connection.
            # Register the actual Car binary_sensor under this same HA device binding.
            conn = RakCarBinarySensor(self.coordinator,key,"Test","Synthetic","connection",*BINARY_SENSOR_TYPES["connection"])
            self.hass.states.async_set(conn.entity_id, "on" if conn.is_on else "off", conn.extra_state_attributes)
            self.registry[conn.entity_id] = SimpleNamespace(domain="binary_sensor",platform="rak_car",unique_id=conn.unique_id,
                                                            disabled_by=None,device_id="device",config_entry_id="source")
            telemetry=self.telemetry.snapshot("gateway",location=False,display=True)["fields"]
            self.assertNotIn("latitude",telemetry);self.assertNotIn("longitude",telemetry)
            self.assertIs(telemetry["connection"]["value"],True)
            coords=self.telemetry.snapshot("gateway",location=True,display=True)["fields"]
            pair=[coords[k] for k in ("latitude","longitude")]
            self.assertEqual([x["value"] for x in pair],list(expected[:2]) if expected else [None,None])
            if expected:
                stamp=datetime.fromtimestamp(expected[2],timezone.utc).isoformat()
                self.assertEqual([x["vehicle_measured_at"] for x in pair],[stamp,stamp])
            if stage=="repeat_B":
                self.assertEqual(pair,[stages[-1]["fields"][k] for k in ("latitude","longitude")])
            stages.append({"stage":stage,"fields":{"latitude":pair[0],"longitude":pair[1],"connection":telemetry["connection"]}})
        # Only this synthetic suite may emit its own constant-coordinate fixtures.
        output=os.environ.get("RAK_SYNTHETIC_GPS_FIXTURE")
        if output:
            Path(output).write_text(json.dumps({"base_utc":at,"stages":stages},separators=(",",":"))+"\n")

if __name__=="__main__":
    main()
