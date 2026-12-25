"""Existing registry identities and user names survive a catalog label change."""
from importlib.util import spec_from_file_location, module_from_spec
from pathlib import Path
from types import SimpleNamespace as NS
from unittest import TestCase
from unittest.mock import patch
import sys

class Entity:
    def __init__(self, uid, name):
        self.unique_id, self._attr_name, self.hass = uid, name, None
        self._attr_device_info = {"identifiers":{("rak_car","1")},"name":"Alpha","model":"X"}

class CatalogNames(TestCase):
    def test_existing_tracker_and_sensors_keep_identity_and_alias(self):
        services = NS()
        entity = NS(config_entry_id="entry", unique_id="rak_car_1_tracker", platform="rak_car", name="My car",
                    original_name="Alpha", entity_id="device_tracker.mine", aliases=["garage"], disabled_by=None)
        device = NS(id="garage",name="Alpha",model="X",name_by_user="Garage alias")
        er = NS(async_get_entity_id=lambda *a: entity.entity_id,
                async_get=lambda _:entity,
                async_update_entity=lambda _,**k:entity.__dict__.update(k))
        dr = NS(async_get_device_by_identifier=lambda *a:device,
                async_update_device=lambda _,**k:device.__dict__.update(k))
        helpers=NS(entity_registry=NS(async_get=lambda _:er),device_registry=NS(async_get=lambda _:dr))
        with patch.dict(sys.modules,{"homeassistant":NS(),"homeassistant.core":NS(callback=lambda f:f),
                                     "homeassistant.helpers":helpers}):
            root=Path(__file__).resolve().parents[1]/"custom_components/rak_car"
            spec=spec_from_file_location("qa_entity_discovery",root/"entity_discovery.py")
            mod=module_from_spec(spec);spec.loader.exec_module(mod)
            listeners=[]
            c=NS(hass=services,catalog=[dict(device_id=1,name="Alpha",model="X")],
                 async_add_catalog_listener=lambda f:listeners.append(f))
            entry=NS(entry_id="entry",async_on_unload=lambda f:None)
            readout,tracker=Entity("rak_car_1_battery","Battery"),Entity("rak_car_1_tracker","Alpha")
            registered=[]
            add=mod.bind_catalog_names(entry,c,registered.extend)
            add([readout,tracker])
            c.catalog=[dict(device_id=1,name="Beta",model="Y")]
            for notify in listeners: notify()
            self.assertEqual(registered,[readout,tracker])
            self.assertEqual((readout._attr_device_info["model"],readout._attr_name,tracker._attr_name),
                             ("Y","Battery","Beta"))
            self.assertEqual((device.name, device.name_by_user, entity.original_name, entity.name, entity.aliases),
                             ("Beta","Garage alias","Beta","My car",["garage"]))
