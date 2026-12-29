#!/usr/bin/env python3
# Contact Bosh-Siemens Home Connect devices
# and connect their messages to the mqtt server
import json
import signal
import ssl
import sys
import time
from threading import Event, Thread

import click
import click_config_file
import paho.mqtt.client as mqtt

from HADiscovery import publish_ha_discovery
from HCDevice import HCDevice
from HCSocket import HCSocket
from utils import clean_international_text, now

SENTINEL = object()


def hcprint(*args):
    print(now(), *args, flush=True)


def connect_mqtt(client, host, port, shutdown, retry_delay=5, max_retry_delay=60):
    """Establish the initial MQTT connection, retrying until the broker is reachable.

    paho only reconnects by itself once loop_forever() is running, so without this
    a broker that is still starting up (e.g. after a host reboot) is fatal.
    """
    while not shutdown.is_set():
        try:
            client.connect(host=host, port=port, keepalive=70)
            return
        except OSError as e:
            hcprint(f"ERROR MQTT broker {host}:{port} not reachable: {e}, retry in {retry_delay}s")
            shutdown.wait(retry_delay)
            retry_delay = min(retry_delay * 2, max_retry_delay)


def handle_device_message(
    msg, mydevice, published_state, client, mqtt_topic, name, debug=False, published_events=None
):
    """Process a device message: update state, publish only changed keys to MQTT.

    If ``published_events`` is a dict, an event is only published when its value
    differs from the last one published for that key. A full value dump
    (/ro/allMandatoryValues on connect, reconnect or /refresh) repeats every
    event's current value, which Home Assistant would otherwise record as a new
    event each time. Pass ``None`` to publish every event (previous behaviour).
    """
    if msg is None or len(msg) == 0:
        return

    if debug:
        hcprint(name, msg)

    changed = {}
    events = {}

    for key in msg.keys():
        val = msg.get(key, None)

        # Dont persist event to the device state
        if ".Event." in key:
            if published_events is not None:
                if published_events.get(key, SENTINEL) == val:
                    continue
                published_events[key] = val
            event_type = {"event_type": val}
            events[key] = event_type
            continue

        # Don't store None for keys we haven't seen yet.
        if key not in mydevice.state and val is None:
            continue
        mydevice.state[key] = val

        # Diff against what was last published, not what's in state.
        old_published = published_state.get(key, SENTINEL)
        if val != old_published:
            changed[key] = val

    if not changed and not events:
        return

    if client.is_connected():
        for key, value in events.items():
            event_topic_name = key.lower().replace(".", "_")
            hcprint(
                name,
                f"publish to {mqtt_topic}/event/{event_topic_name}",
            )
            client.publish(
                f"{mqtt_topic}/event/{event_topic_name}",
                json.dumps(value),
                retain=True,
            )
        if changed:
            if debug:
                hcprint(name, f"publishing {len(changed)} changed keys: {json.dumps(changed)}")
            for key, value in changed.items():
                state_topic_name = key.lower().replace(".", "_")
                if isinstance(value, dict):
                    value = json.dumps(value)
                client.publish(
                    f"{mqtt_topic}/state/{state_topic_name}",
                    str(value),
                    retain=True,
                )
                published_state[key] = changed[key]
    else:
        hcprint(
            name,
            "ERROR Unable to publish update as mqtt is not connected.",
        )


@click.command()
@click.option("-d", "--devices_file", default="config/devices.json")
@click.option("-h", "--mqtt_host", default="localhost")
@click.option("-p", "--mqtt_prefix", default="homeconnect/")
@click.option("--mqtt_port", default=1883, type=int)
@click.option("--mqtt_username")
@click.option("--mqtt_password")
@click.option("--mqtt_ssl", is_flag=True)
@click.option("--mqtt_cafile")
@click.option("--mqtt_certfile")
@click.option("--mqtt_keyfile")
@click.option("--mqtt_clientname", default="hcpy1")
@click.option("--domain_suffix", default="")
@click.option("--debug/--no-debug", default=False)
@click.option("--ha-discovery", is_flag=True)
@click.option("--discovery_file", default="config/discovery.yaml")
@click.option("--events_as_sensors", is_flag=True)
@click_config_file.configuration_option()
def hc2mqtt(
    devices_file: str,
    mqtt_host: str,
    mqtt_prefix: str,
    mqtt_port: int,
    mqtt_username: str,
    mqtt_password: str,
    mqtt_ssl: bool,
    mqtt_cafile: str,
    mqtt_certfile: str,
    mqtt_keyfile: str,
    mqtt_clientname: str,
    domain_suffix: str,
    debug: bool,
    ha_discovery: bool,
    discovery_file: str,
    events_as_sensors: bool,
):

    def on_connect(client, userdata, flags, rc):
        if rc == 5:
            hcprint(f"ERROR MQTT connection failed: unauthorized - {rc}")
        elif rc == 0:
            hcprint(f"MQTT connection established: {rc}")
            client.publish(f"{mqtt_prefix}LWT", payload="online", qos=0, retain=True)
            # Re-subscribe to all device topics on reconnection
            for device in devices:
                cleaned_name = clean_international_text(device["name"])
                mqtt_set_topic = f"{mqtt_prefix}{cleaned_name}/set"
                hcprint(device["name"], f"set topic: {mqtt_set_topic}")
                client.subscribe(mqtt_set_topic)
                mqtt_refresh_topic = f"{mqtt_prefix}{cleaned_name}/refresh"
                hcprint(device["name"], f"refresh topic: {mqtt_refresh_topic}")
                client.subscribe(mqtt_refresh_topic)
                for value in device["features"]:
                    # If the device has the ActiveProgram feature it allows programs to be started
                    # and scheduled via /ro/activeProgram
                    if "name" in device["features"][value]:
                        if "BSH.Common.Root.ActiveProgram" == device["features"][value]["name"]:
                            mqtt_active_program_topic = (
                                f"{mqtt_prefix}{cleaned_name}/activeProgram"
                            )
                            hcprint(device["name"], f"program topic: {mqtt_active_program_topic}")
                            client.subscribe(mqtt_active_program_topic)
                        # If the device has the SelectedProgram feature it allows programs to be
                        # selected via /ro/selectedProgram
                        if "BSH.Common.Root.SelectedProgram" == device["features"][value]["name"]:
                            mqtt_selected_program_topic = (
                                f"{mqtt_prefix}{cleaned_name}/selectedProgram"
                            )
                            hcprint(
                                device["name"], f"program topic: {mqtt_selected_program_topic}"
                            )
                            client.subscribe(mqtt_selected_program_topic)
        else:
            hcprint(f"ERROR MQTT connection failed: {rc}")

    def on_disconnect(client, userdata, rc):
        hcprint(f"ERROR MQTT client disconnected: {rc}")

    def on_message(client, userdata, msg):
        mqtt_state = msg.payload.decode()
        mqtt_topic = msg.topic.split("/")
        hcprint(f"{msg.topic} received mqtt message {mqtt_state}")

        try:
            if len(mqtt_topic) >= 2:
                device_name = mqtt_topic[-2]
                topic = mqtt_topic[-1]
            else:
                raise Exception(f"Invalid mqtt topic {msg.topic}.")

            # Any payload: re-request the full value set, as on connect. Some
            # values are never pushed as changes (e.g. an oven's
            # Cooking.Oven.Status.Cavity.001.CurrentTemperature) and are only
            # returned by /ro/allMandatoryValues. Only changed values are
            # republished, so polling this is cheap.
            if topic == "refresh":
                if dev[device_name].connected:
                    dev[device_name].get("/ro/allMandatoryValues")
                else:
                    hcprint(device_name, "ERROR cant refresh as websocket is not connected")
                return

            try:
                msg = json.loads(mqtt_state)
            except ValueError as e:
                raise ValueError(f"Invalid JSON in message: {mqtt_state}.") from e

            if topic == "set":
                resource = "/ro/values"
            elif topic == "activeProgram":
                resource = "/ro/activeProgram"
            elif topic == "selectedProgram":
                resource = "/ro/selectedProgram"
            else:
                raise Exception(f"Payload topic {topic} is unknown.")

            if dev[device_name].connected:
                dev[device_name].get(resource, 1, "POST", msg)
            else:
                hcprint(device_name, "ERROR cant send message as websocket is not connected")
        except Exception as e:
            print(now(), device_name, "ERROR", e, file=sys.stderr, flush=True)

    masked_password = "***" if mqtt_password else None
    click.echo(
        f"Hello {devices_file=} {mqtt_host=} {mqtt_prefix=} "
        f"{mqtt_port=} {mqtt_username=} mqtt_password={masked_password!r} "
        f"{mqtt_ssl=} {mqtt_cafile=} {mqtt_certfile=} {mqtt_keyfile=} {mqtt_clientname=}"
        f"{domain_suffix=} {debug=} {ha_discovery=}"
    )

    with open(devices_file, "r") as f:
        devices = json.load(f)

    client = mqtt.Client(mqtt_clientname)

    if mqtt_username and mqtt_password:
        client.username_pw_set(mqtt_username, mqtt_password)

    if mqtt_ssl:
        if mqtt_cafile and mqtt_certfile and mqtt_keyfile:
            client.tls_set(
                ca_certs=mqtt_cafile,
                certfile=mqtt_certfile,
                keyfile=mqtt_keyfile,
                cert_reqs=ssl.CERT_REQUIRED,
            )
        else:
            client.tls_set(cert_reqs=ssl.CERT_NONE)

    client.will_set(f"{mqtt_prefix}LWT", payload="offline", qos=0, retain=True)
    client.on_connect = on_connect
    client.on_disconnect = on_disconnect
    client.on_message = on_message

    shutdown = Event()

    def handle_exit(signum, frame):
        shutdown.set()
        sys.exit(128 + signum)

    signal.signal(signal.SIGTERM, handle_exit)
    signal.signal(signal.SIGINT, handle_exit)

    connect_mqtt(client, mqtt_host, mqtt_port, shutdown)

    for device in devices:
        mqtt_topic = mqtt_prefix + clean_international_text(device["name"])
        thread = Thread(
            target=client_connect,
            args=(
                client,
                device,
                mqtt_topic,
                domain_suffix,
                debug,
                shutdown,
                ha_discovery,
                discovery_file,
                events_as_sensors,
            ),
            daemon=True,
        )
        thread.start()

    client.loop_forever()


global dev
dev = {}


def client_connect(
    client,
    device,
    mqtt_topic,
    domain_suffix,
    debug,
    shutdown=None,
    ha_discovery=False,
    discovery_file=None,
    events_as_sensors=False,
):
    host = device["host"]
    name = device["name"]
    mydevice = None
    published_state = {}
    # Unlike published_state this is NOT cleared on reconnect: a reconnect
    # re-sends every event's current value, and republishing those would show
    # up in Home Assistant as a burst of duplicate events (issue #269).
    published_events = {}
    discovery_published = False

    def on_message(msg):
        nonlocal discovery_published
        try:
            handle_device_message(
                msg,
                mydevice,
                published_state,
                client,
                mqtt_topic,
                name,
                debug,
                published_events=published_events,
            )
            # Wait until /ci/info or /iz/info has been processed so discovery
            # has access to MAC, firmware, etc.
            device_info_ready = "mac" in mydevice.state or "swVersion" in mydevice.state
            if ha_discovery and not discovery_published and device_info_ready:
                publish_ha_discovery(
                    discovery_file, device, mydevice.state, client, mqtt_topic, events_as_sensors
                )
                discovery_published = True
        except Exception as e:
            print(repr(e))

    def on_open(ws):
        client.publish(f"{mqtt_topic}/LWT", "online", retain=True)

    def on_close(ws, code, message):
        client.publish(f"{mqtt_topic}/LWT", "offline", retain=True)
        hcprint(device["name"], "websocket closed, reconnecting...")

    retry_delay = 5
    while not (shutdown and shutdown.is_set()):
        try:
            ws = HCSocket(host, device["key"], device.get("iv", None), domain_suffix, debug)
            mydevice = HCDevice(ws, device, debug)
            published_state.clear()
            discovery_published = False  # Re-publish discovery on each new connection.
            dev[clean_international_text(name)] = mydevice
            hcprint(name, f"connecting to {host}")
            mydevice.run_forever(on_message=on_message, on_open=on_open, on_close=on_close)
            hcprint(name, f"not connected {host}")
            retry_delay = 5
        except Exception as e:
            print(now(), device["name"], "ERROR", e, file=sys.stderr, flush=True)
            client.publish(f"{mqtt_topic}/LWT", "offline", retain=True)

        hcprint(name, f"reconnecting in {retry_delay}s")
        if shutdown:
            shutdown.wait(retry_delay)
        else:
            time.sleep(retry_delay)
        retry_delay = min(retry_delay * 2, 60)


if __name__ == "__main__":
    hc2mqtt(auto_envvar_prefix="HCPY")
