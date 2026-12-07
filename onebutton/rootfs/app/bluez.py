"""BlueZ D-Bus peripheral for the app's existing OneButton enrollment flow."""

import asyncio
import re

from dbus_next import BusType, DBusError, Variant
from dbus_next.aio import MessageBus
from dbus_next.constants import PropertyAccess
from dbus_next.service import ServiceInterface, dbus_property, method

from protocol import CONFIG_UUID, LED_UUID, SERIAL_UUID, SERVICE_UUID, button_name

ROOT = "/org/onebutton"
SERVICE = ROOT + "/service0"
ADVERTISEMENT = "/org/onebutton_advertisement"
GATT_SERVICE = "org.bluez.GattService1"
GATT_CHAR = "org.bluez.GattCharacteristic1"
GATT_DESC = "org.bluez.GattDescriptor1"
ADV_MANAGER = "org.bluez.LEAdvertisingManager1"


class Application(ServiceInterface):
    def __init__(self):
        # dbus-next supplies ObjectManager and GetManagedObjects for exported paths.
        super().__init__("org.onebutton.Application1")


class Service(ServiceInterface):
    def __init__(self):
        super().__init__(GATT_SERVICE)

    @dbus_property(access=PropertyAccess.READ)
    def UUID(self) -> 's':
        return SERVICE_UUID

    @dbus_property(access=PropertyAccess.READ)
    def Primary(self) -> 'b':
        return True

    @dbus_property(access=PropertyAccess.READ)
    def Includes(self) -> 'ao':
        return []

    def properties(self):
        return {"UUID": Variant("s", SERVICE_UUID), "Primary": Variant("b", True),
                "Includes": Variant("ao", [])}


def offset(options):
    return options["offset"].value if "offset" in options else 0


class Characteristic(ServiceInterface):
    def __init__(self, uuid, field, controller, writable):
        super().__init__(GATT_CHAR)
        self.uuid, self.field = uuid, field
        self.controller, self.writable = controller, writable

    @dbus_property(access=PropertyAccess.READ)
    def UUID(self) -> 's':
        return self.uuid

    @dbus_property(access=PropertyAccess.READ)
    def Service(self) -> 'o':
        return SERVICE

    @dbus_property(access=PropertyAccess.READ)
    def Flags(self) -> 'as':
        return ["read", "write"] if self.writable else ["read"]

    def properties(self):
        return {"UUID": Variant("s", self.uuid), "Service": Variant("o", SERVICE),
                "Flags": Variant("as", ["read", "write"] if self.writable else ["read"])}

    @method()
    def ReadValue(self, options: 'a{sv}') -> 'ay':
        value = self.controller.read(self.field)
        start = offset(options)
        if start > len(value):
            raise DBusError("org.bluez.Error.InvalidOffset", "Invalid offset.")
        self.controller.emit("read", field=self.field, offset=start, length=len(value[start:]))
        return value[start:]

    @method()
    def WriteValue(self, value: 'ay', options: 'a{sv}'):
        if not self.writable:
            raise DBusError("org.bluez.Error.NotPermitted", "Read-only characteristic.")
        if offset(options):
            raise DBusError("org.bluez.Error.InvalidOffset", "Pairing requires offset zero.")
        if options.get("prepare-authorize", Variant("b", False)).value:
            raise DBusError("org.bluez.Error.NotSupported", "Prepared writes are not supported.")
        try:
            self.controller.write(self.field, bytes(value), options)
        except PermissionError as exc:
            raise DBusError("org.bluez.Error.NotPermitted", str(exc)) from None
        except ValueError:
            raise DBusError("org.bluez.Error.InvalidValueLength", "Invalid command or length.") from None
        except Exception:
            self.controller.emit("write_failed", field=self.field, reason="configuration_not_saved")
            raise DBusError("org.bluez.Error.Failed", "Configuration could not be saved.") from None


class Description(ServiceInterface):
    def __init__(self, characteristic, label):
        super().__init__(GATT_DESC)
        self.characteristic, self.label = characteristic, label

    @dbus_property(access=PropertyAccess.READ)
    def UUID(self) -> 's':
        return "00002901-0000-1000-8000-00805f9b34fb"

    @dbus_property(access=PropertyAccess.READ)
    def Characteristic(self) -> 'o':
        return self.characteristic

    @dbus_property(access=PropertyAccess.READ)
    def Flags(self) -> 'as':
        return ["read"]

    def properties(self):
        return {"UUID": Variant("s", self.UUID), "Characteristic": Variant("o", self.characteristic),
                "Flags": Variant("as", ["read"])}

    @method()
    def ReadValue(self, options: 'a{sv}') -> 'ay':
        value = self.label.encode()
        start = offset(options)
        if start > len(value):
            raise DBusError("org.bluez.Error.InvalidOffset", "Invalid offset.")
        return value[start:]


class Advertisement(ServiceInterface):
    def __init__(self, serial):
        super().__init__("org.bluez.LEAdvertisement1")
        self.serial = serial
        self._tx_power = 0

    @dbus_property(access=PropertyAccess.READ)
    def Type(self) -> 's':
        return "peripheral"

    @dbus_property(access=PropertyAccess.READ)
    def ServiceUUIDs(self) -> 'as':
        return [SERVICE_UUID]

    @dbus_property(access=PropertyAccess.READ)
    def LocalName(self) -> 's':
        return button_name(self.serial)

    @dbus_property(access=PropertyAccess.READWRITE)
    def TxPower(self) -> 'n':
        return self._tx_power

    @TxPower.setter
    def TxPower(self, value: 'n'):
        # BlueZ writes the controller-selected power back after registration.
        # Do not emit a change signal: that would ask BlueZ to register it again.
        self._tx_power = value

    @method()
    def Release(self):
        pass


class BlueZ:
    def __init__(self, adapter):
        if not re.fullmatch(r"hci\d+", adapter):
            raise ValueError("Choose an adapter such as hci0.")
        self.adapter = adapter
        self.path = "/org/bluez/" + adapter
        self.bus = None
        self.advertising = self.registered = False
        self.exported = []

    async def connect(self):
        self.bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        root = self.bus.get_proxy_object("org.bluez", "/", await self.bus.introspect("org.bluez", "/"))
        self.objects = root.get_interface("org.freedesktop.DBus.ObjectManager")
        objects = await self.objects.call_get_managed_objects()
        interfaces = objects.get(self.path, {})
        if any(name not in interfaces for name in ("org.bluez.Adapter1", "org.bluez.GattManager1", ADV_MANAGER)):
            raise RuntimeError(f"{self.adapter} must support BLE peripheral mode and GATT advertising.")
        props = interfaces["org.bluez.Adapter1"]
        if not props["Powered"].value:
            raise RuntimeError(f"{self.adapter} is powered off. Enable it in Home Assistant's Bluetooth settings.")
        self.address = props["Address"].value
        self.address_type = props["AddressType"].value
        self.serial = bytes.fromhex(self.address.replace(":", ""))
        if len(self.serial) != 6 or self.serial == bytes(6):
            raise RuntimeError("The adapter has no usable Bluetooth identity address.")
        if self.address_type not in ("public", "random"):
            raise RuntimeError("The adapter reports an unsupported address type.")
        if self.address_type == "random" and self.serial[0] & 0xc0 != 0xc0:
            raise RuntimeError("The adapter requires a stable identity address.")
        proxy = self.bus.get_proxy_object("org.bluez", self.path,
                                         await self.bus.introspect("org.bluez", self.path))
        self.gatt = proxy.get_interface("org.bluez.GattManager1")
        self.ads = proxy.get_interface(ADV_MANAGER)
        self.props = proxy.get_interface("org.freedesktop.DBus.Properties")

    async def publish(self, controller):
        objects = [(SERVICE, Service())]
        for i, (uuid, field) in enumerate(((LED_UUID, "LED"), (CONFIG_UUID, "Temp"), (SERIAL_UUID, "SERIAL"))):
            path = f"{SERVICE}/char{i}"
            objects.append((path, Characteristic(uuid, field, controller, field != "SERIAL")))
            objects.append((path + "/desc0", Description(path, field)))
        for path, obj in [(ROOT, Application()), *objects, (ADVERTISEMENT, Advertisement(self.serial))]:
            self.bus.export(path, obj)
            self.exported.append(path)
        await self.gatt.call_register_application(ROOT, {})
        self.registered = True
        if controller.pairing_open:
            await self.start_discovery()

    async def start_discovery(self):
        if not self.advertising:
            await self.ads.call_register_advertisement(ADVERTISEMENT, {})
            self.advertising = True

    async def stop_discovery(self):
        if self.advertising:
            await self.ads.call_unregister_advertisement(ADVERTISEMENT)
            self.advertising = False

    async def require_idle_radio(self):
        # Direct HCI commands cannot share advertising ownership with BlueZ.
        # Leave scans running, but refuse to interrupt other advertisements/connections.
        for _ in range(20):
            count = (await self.props.call_get(ADV_MANAGER, "ActiveInstances")).value
            if count == 0:
                break
            await asyncio.sleep(0.05)
        else:
            raise RuntimeError("Another service is advertising on this adapter. Use a dedicated adapter.")
        objects = await self.objects.call_get_managed_objects()
        for path, interfaces in objects.items():
            device = interfaces.get("org.bluez.Device1", {})
            if path.startswith(self.path + "/") and device.get("Connected", Variant("b", False)).value:
                raise RuntimeError("The adapter has an active connection. Close the phone's button setup first.")

    async def close(self):
        if self.bus is None:
            return
        try:
            await self.stop_discovery()
            if self.registered:
                await self.gatt.call_unregister_application(ROOT)
        finally:
            for path in reversed(self.exported):
                self.bus.unexport(path)
            self.bus.disconnect()
