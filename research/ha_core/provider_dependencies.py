"""Check package installation in the target HA runtime without vehicle traffic."""
import json
from pathlib import Path
import homeassistant
from homeassistant.util import package

manifest = json.loads(Path("/candidate/custom_components/rak_car/manifest.json").read_text())
constraints = str(Path(homeassistant.__file__).parent / "package_constraints.txt")
assert Path(constraints).is_file()
for requirement in manifest["requirements"]:
    if not package.is_installed(requirement):
        assert package.install_package(requirement, constraints=constraints), requirement
    assert package.is_installed(requirement), requirement

from starline import StarlineDevice
from pandora_cas.account import PandoraOnlineAccount
from pandora_cas.errors import AuthenticationError
from pandora_cas.enums import BitStatus, Features, PandoraDeviceTypes, CommandID

assert callable(StarlineDevice.update)
assert callable(PandoraOnlineAccount.async_authenticate)
assert callable(PandoraOnlineAccount.async_listen_for_updates)
assert callable(PandoraOnlineAccount.async_request_updates)
assert BitStatus.LOCKED and Features.AUTOSTART and Features.NO_AUTORUN
assert PandoraDeviceTypes.ALARM and CommandID.START_ENGINE
print("PASS: real HA package constraints, installed provider libraries and required interfaces")
