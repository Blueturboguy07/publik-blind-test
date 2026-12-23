#!/usr/bin/python3
"""The one job of Iris's Linux box: sign an iPhone app for one phone and install it on that phone.

It runs inside the box (Alpine Linux in a virtual machine, no disk, no network). The Mac side shares one work folder
(/work) with `job.json`, the app file (.ipa), the signing identity (PEM files, or a .p12 and its password file) and
the signing profiles. The box reaches the iPhone through the Mac's own phone service (usbmuxd): it connects to the Mac over a
virtual socket and the Mac passes the bytes on. No Xcode tool is used anywhere.

It prints one line per step, `IRISBOX {...}`, which the Mac side reads for the progress bar, and it writes
`result.json` at the end. Only the Python standard library is used; the signing itself is done by `rcodesign`.

The same file also runs on a Mac for tests: with no "muxVsockPort" in the job it talks to /var/run/usbmuxd.
"""
import hashlib, json, os, plistlib, shutil, socket, ssl, stat, struct, subprocess, sys, tempfile, zipfile  # WINDOWS: stat, zipfile

WORK = os.environ.get("IRISBOX_WORK", "/work")
SCRATCH = os.environ.get("IRISBOX_SCRATCH", "/tmp/irisbox")
RCODESIGN = os.environ.get("IRISBOX_RCODESIGN", "/usr/local/bin/rcodesign")
# WINDOWS: there is no Linux box on Windows (Iris decision W1). The Host runs this file with the bundled Python and sets
# IRISBOX_WORK (the job folder), IRISBOX_SCRATCH (a new folder inside it) and IRISBOX_RCODESIGN (rcodesign.exe). With no
# value the scratch folder is in the user's temp folder and the signer is rcodesign.exe beside this file.
IS_WINDOWS = os.name == "nt"
# WINDOWS (wave 6 machine check): these agent sentences reach the screen as they are (isPlainSentence), so they get the
# D41 twin "Mac" -> "PC", the same words as src/ui/copy/phone-engine.ts (Windows deck: agentNoCable, agentNotTrustedYet,
# agentNotTrusted).
THIS_COMPUTER = "PC" if IS_WINDOWS else "Mac"
if IS_WINDOWS:
    SCRATCH = os.environ.get("IRISBOX_SCRATCH", os.path.join(tempfile.gettempdir(), "irisbox"))
    RCODESIGN = os.environ.get("IRISBOX_RCODESIGN", os.path.join(os.path.dirname(os.path.abspath(__file__)), "rcodesign.exe"))
# WINDOWS: the phone service (Apple Mobile Device Service, from Apple Devices or iTunes) listens on this TCP address.
MUX_TCP_ADDRESS = ("127.0.0.1", 27015)
MUX_BASE = {"ClientVersionString": "irisbox", "ProgName": "irisbox", "kLibUSBMuxVersion": 3}
JOB = {}


class JobError(Exception):
    """A failure with a short code for the log and one plain sentence for the person."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def say(stage, **more):
    print("IRISBOX " + json.dumps({"stage": stage, **more}), flush=True)


# ---------------------------------------------------------------------------------------------------------------
# The phone: usbmuxd, lockdown, the file service (AFC) and the install service
# ---------------------------------------------------------------------------------------------------------------

def read_exact(connection, count):
    data = bytearray()
    while len(data) < count:
        chunk = connection.recv(min(count - len(data), 1 << 16))
        if not chunk:
            raise JobError("phone_link_closed", "The link to the iPhone closed. Check the cable and try again.")
        data += chunk
    return bytes(data)


def mux_open():
    port = JOB.get("muxVsockPort")
    if port:
        connection = socket.socket(socket.AF_VSOCK, socket.SOCK_STREAM)
        connection.settimeout(60)
        connection.connect((2, int(port)))  # 2 is the host (the Mac)
    elif IS_WINDOWS:
        # WINDOWS: no muxVsockPort in the job (no box) and no Unix socket: the same protocol on TCP 127.0.0.1:27015.
        connection = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        connection.settimeout(60)
        connection.connect(MUX_TCP_ADDRESS)
    else:
        connection = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        connection.settimeout(60)
        connection.connect("/var/run/usbmuxd")
    return connection


def mux_ask(connection, message):
    body = plistlib.dumps({**MUX_BASE, **message}, fmt=plistlib.FMT_XML)
    connection.sendall(struct.pack("<IIII", 16 + len(body), 1, 8, 1) + body)
    length = struct.unpack("<I", read_exact(connection, 4))[0]
    return plistlib.loads(read_exact(connection, length - 4)[12:])


def plist_send(connection, message):
    body = plistlib.dumps(message, fmt=plistlib.FMT_XML)
    connection.sendall(struct.pack(">I", len(body)) + body)


def plist_read(connection):
    length = struct.unpack(">I", read_exact(connection, 4))[0]
    return plistlib.loads(read_exact(connection, length))


def phones_to_use(devices, wanted_serial=None, any_link=False):
    """The iPhones a job may talk to, from the phone service's list. THE CABLE ONLY (Mann, 2026-12-11: "remove wifi
    install only do thru tether"): an iPhone that the Mac sees over Wi-Fi alone is not used. `any_link` is for tests."""
    if wanted_serial:
        devices = [d for d in devices if d.get("Properties", {}).get("SerialNumber") == wanted_serial]
    on_cable = [d for d in devices if d.get("Properties", {}).get("ConnectionType") == "USB"]
    if any_link:
        return on_cable + [d for d in devices if d not in on_cable]
    if not on_cable and devices:
        raise JobError("no_cable", "Connect your iPhone to this " + THIS_COMPUTER + " with a cable. Iris installs through the cable only.")
    return on_cable


class Phone:
    def __init__(self, wanted_serial=None, any_link=None):
        if any_link is None:
            any_link = bool(JOB.get("anyLink") or JOB.get("allowWifi"))  # absent: the cable-only rule
        listing = mux_open()
        devices = mux_ask(listing, {"MessageType": "ListDevices"}).get("DeviceList", [])
        listing.close()
        devices = phones_to_use(devices, wanted_serial, any_link=any_link)
        if not devices:
            raise JobError("no_phone", "Iris does not see an iPhone. Connect it with a cable and unlock it.")
        self.device_id = devices[0]["DeviceID"]
        properties = devices[0]["Properties"]
        self.serial = properties["SerialNumber"]
        self.link = properties.get("ConnectionType", "")
        reader = mux_open()
        answer = mux_ask(reader, {"MessageType": "ReadPairRecord", "PairRecordID": self.serial})
        reader.close()
        if "PairRecordData" not in answer:
            raise JobError("not_paired", "This " + THIS_COMPUTER + " is not trusted by the iPhone yet. Unlock the iPhone and tap Trust.")
        self.record = plistlib.loads(answer["PairRecordData"])
        handle, self.identity_path = tempfile.mkstemp(prefix="pair-", suffix=".pem")
        if hasattr(os, "fchmod"):  # WINDOWS: no os.fchmod before Python 3.13; the job's temp folder is the user's only
            os.fchmod(handle, 0o600)
        os.write(handle, self.record["HostCertificate"] + b"\n" + self.record["HostPrivateKey"])
        os.close(handle)
        self.lockdown = None

    def close(self):
        try:
            os.remove(self.identity_path)
        except OSError:
            pass

    def connect(self, port):
        connection = mux_open()
        answer = mux_ask(connection, {"MessageType": "Connect", "DeviceID": self.device_id,
                                      "PortNumber": socket.htons(port)})
        if answer.get("Number") != 0:
            raise JobError("phone_port_refused", "The iPhone did not answer. Unlock it and try again.")
        return connection

    def secure(self, connection):
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
        try:
            context.set_ciphers("ALL:@SECLEVEL=0")
        except ssl.SSLError:
            pass
        context.load_cert_chain(self.identity_path)
        return context.wrap_socket(connection)

    def open_lockdown(self):
        connection = self.connect(62078)
        plist_send(connection, {"Label": "irisbox", "Request": "QueryType"})
        plist_read(connection)
        plist_send(connection, {"Label": "irisbox", "Request": "StartSession",
                                "HostID": self.record["HostID"], "SystemBUID": self.record["SystemBUID"]})
        session = plist_read(connection)
        if session.get("Error"):
            code = session["Error"]
            if code in ("PasswordProtected", "DeviceLocked"):
                raise JobError("phone_locked", "Unlock the iPhone, then try again.")
            if code in ("InvalidHostID", "PairingDialogResponsePending", "UserDeniedPairing"):
                raise JobError("not_paired", "This " + THIS_COMPUTER + " is not trusted by the iPhone. Unlock the iPhone and tap Trust.")
            raise JobError("lockdown_" + code, "The iPhone refused the connection (" + code + ").")
        if session.get("EnableSessionSSL"):
            connection = self.secure(connection)
        self.lockdown = connection

    def value(self, key, domain=None):
        request = {"Label": "irisbox", "Request": "GetValue", "Key": key}
        if domain:
            request["Domain"] = domain
        plist_send(self.lockdown, request)
        return plist_read(self.lockdown).get("Value")

    def service(self, name):
        plist_send(self.lockdown, {"Label": "irisbox", "Request": "StartService", "Service": name})
        started = plist_read(self.lockdown)
        if started.get("Error"):
            code = started["Error"]
            if code in ("PasswordProtected", "DeviceLocked"):
                raise JobError("phone_locked", "Unlock the iPhone, then try again.")
            raise JobError("service_" + code, "The iPhone did not start its install service (" + code + ").")
        connection = self.connect(started["Port"])
        if started.get("EnableServiceSSL"):
            connection = self.secure(connection)
        return connection


AFC_MAGIC = b"CFA6LPAA"
AFC_STATUS, AFC_MAKE_DIR, AFC_FILE_OPEN, AFC_FILE_OPEN_RESULT, AFC_FILE_WRITE, AFC_FILE_CLOSE = 0x01, 0x09, 0x0D, 0x0E, 0x10, 0x14


class FileService:
    """The iPhone's file service, as far as an upload needs it."""

    def __init__(self, connection):
        self.connection, self.number = connection, 0

    def call(self, operation, header_payload, data=b""):
        self.number += 1
        this_length = 40 + len(header_payload)
        self.connection.sendall(AFC_MAGIC + struct.pack("<QQQQ", this_length + len(data), this_length, self.number, operation)
                                + header_payload)
        if data:
            self.connection.sendall(data)
        header = read_exact(self.connection, 40)
        entire, this, _, answer_operation = struct.unpack("<QQQQ", header[8:])
        payload = read_exact(self.connection, entire - 40) if entire > 40 else b""
        if answer_operation == AFC_STATUS:
            status = struct.unpack("<Q", payload[:8])[0] if len(payload) >= 8 else 0
            if status != 0:
                raise JobError("phone_file_error", "The iPhone refused the app file (file error %d)." % status)
        return answer_operation, payload

    def make_dir(self, path):
        self.call(AFC_MAKE_DIR, path.encode() + b"\0")

    def upload(self, local_path, remote_path, progress):
        operation, payload = self.call(AFC_FILE_OPEN, struct.pack("<Q", 3) + remote_path.encode() + b"\0")  # 3: write
        if operation != AFC_FILE_OPEN_RESULT:
            raise JobError("phone_file_error", "The iPhone did not open the app file for writing.")
        handle = payload[:8]
        total, sent = os.path.getsize(local_path), 0
        with open(local_path, "rb") as file:
            while True:
                block = file.read(1 << 20)
                if not block:
                    break
                self.call(AFC_FILE_WRITE, handle, block)
                sent += len(block)
                progress(sent / total if total else 1.0)
        self.call(AFC_FILE_CLOSE, handle)


def install_on_phone(phone, ipa_path, bundle_id):
    files = FileService(phone.service("com.apple.afc"))
    try:
        files.make_dir("PublicStaging")
    except JobError:
        pass
    remote = "PublicStaging/" + bundle_id + ".ipa"
    last = [-1.0]

    def upload_progress(fraction):
        if fraction - last[0] >= 0.02 or fraction >= 1.0:
            last[0] = fraction
            say("copy", fraction=round(fraction, 3))

    say("copy", fraction=0.0, megabytes=round(os.path.getsize(ipa_path) / 1e6, 1))
    files.upload(ipa_path, remote, upload_progress)
    files.connection.close()

    proxy = phone.service("com.apple.mobile.installation_proxy")
    proxy.settimeout(600)
    plist_send(proxy, {"Command": "Install", "PackagePath": remote,
                       "ClientOptions": {"PackageType": "Developer", "CFBundleIdentifier": bundle_id}})
    say("install", fraction=0.0)
    while True:
        answer = plist_read(proxy)
        if answer.get("Error"):
            code, detail = answer["Error"], str(answer.get("ErrorDescription", ""))[:300]
            sentence = "The iPhone refused the app (" + code + ")."
            if code in ("ApplicationVerificationFailed", "MismatchedApplicationIdentifierEntitlement"):
                sentence = "The iPhone refused the app's signature. The signing profile does not fit this app or this iPhone."
            elif code == "DeviceOSVersionTooLow":
                sentence = "This iPhone's system is older than the app needs."
            elif code == "APIInternalError" and "space" in detail.lower():
                sentence = "The iPhone has no room for the app."
            raise JobError("install_" + code, sentence + ((" " + detail) if JOB.get("debug") else ""))
        status = answer.get("Status", "")
        percent = answer.get("PercentComplete")
        if status == "Complete":
            say("install", fraction=1.0)
            break
        if percent is not None:
            say("install", fraction=round(percent / 100.0, 3), step=status)
    proxy.close()


def installed_apps(phone, bundle_ids):
    """Which of these apps the phone has: bundle id -> its version facts. An app the phone does not have is not a key."""
    proxy = phone.service("com.apple.mobile.installation_proxy")
    plist_send(proxy, {"Command": "Lookup", "ClientOptions": {"BundleIDs": list(bundle_ids), "ReturnAttributes": [
        "CFBundleIdentifier", "CFBundleShortVersionString", "CFBundleVersion"]}})
    found = {}
    while True:
        answer = plist_read(proxy)
        found.update(answer.get("LookupResult") or {})
        if answer.get("Error"):
            proxy.close()
            raise JobError("lookup_" + str(answer["Error"]), "The iPhone did not say which apps it has.")
        if answer.get("Status") == "Complete":
            break
    proxy.close()
    return found


def is_installed(phone, bundle_id):
    return installed_apps(phone, [bundle_id]).get(bundle_id)


# ---------------------------------------------------------------------------------------------------------------
# The app: profiles, entitlements, signing
# ---------------------------------------------------------------------------------------------------------------

def read_profile(path):
    data = open(path, "rb").read()
    start, end = data.find(b"<?xml"), data.find(b"</plist>")
    if start < 0 or end < 0:
        raise JobError("bad_profile", "A signing profile could not be read.")
    profile = plistlib.loads(data[start:end + len(b"</plist>")])
    profile["_path"] = path
    return profile


def profile_for(bundle_id, profiles):
    """The profile whose app id names this bundle exactly; else the wildcard profile with the longest match."""
    best, best_length = None, -1
    for profile in profiles:
        app_id = profile.get("Entitlements", {}).get("application-identifier", "")
        pattern = app_id.split(".", 1)[1] if "." in app_id else ""
        if pattern == bundle_id:
            return profile
        if pattern.endswith("*") and bundle_id.startswith(pattern[:-1]) and len(pattern) > best_length:
            best, best_length = profile, len(pattern)
    return best


def signature_entitlements(binary_path):
    """The entitlements an app part asks for: read from the signature it came with (also an ad hoc one). None: no signature."""
    data = open(binary_path, "rb").read()
    offset = 0
    if data[:4] in (b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"):  # more than one processor kind: take the first
        offset = struct.unpack(">I", data[16:20])[0] if data[:4] == b"\xca\xfe\xba\xbe" else struct.unpack(">Q", data[16:24])[0]
    if data[offset:offset + 4] != b"\xcf\xfa\xed\xfe":
        return None
    command_count = struct.unpack_from("<I", data, offset + 16)[0]
    position = offset + 32
    for _ in range(command_count):
        command, size = struct.unpack_from("<II", data, position)
        if command == 0x1D:  # the code signature
            blob_offset, _ = struct.unpack_from("<II", data, position + 8)
            base = offset + blob_offset
            magic, _, count = struct.unpack_from(">III", data, base)
            if magic != 0xFADE0CC0:
                return None
            for index in range(count):
                _, entry_offset = struct.unpack_from(">II", data, base + 12 + index * 8)
                entry_magic, entry_length = struct.unpack_from(">II", data, base + entry_offset)
                if entry_magic == 0xFADE7171:
                    body = data[base + entry_offset + 8: base + entry_offset + entry_length]
                    try:
                        return plistlib.loads(body)
                    except Exception:
                        return {}
            return {}
        position += size
    return None


# What the profile alone decides. Everything else is granted only when the app part asks for it AND the profile allows it.
PROFILE_DECIDES = ("application-identifier", "com.apple.developer.team-identifier", "get-task-allow", "keychain-access-groups")


def entitlements_for(bundle_id, asked, profile):
    allowed = profile.get("Entitlements", {})
    team = (profile.get("TeamIdentifier") or [allowed.get("com.apple.developer.team-identifier", "")])[0]
    final = {"application-identifier": team + "." + bundle_id}
    if "com.apple.developer.team-identifier" in allowed:
        final["com.apple.developer.team-identifier"] = team
    if "get-task-allow" in allowed:
        final["get-task-allow"] = allowed["get-task-allow"]
    if "keychain-access-groups" in allowed:
        final["keychain-access-groups"] = [group.replace("*", bundle_id) for group in allowed["keychain-access-groups"]]
    left_out = []
    for key, value in (asked or {}).items():
        if key in PROFILE_DECIDES:
            continue
        if key not in allowed:
            left_out.append(key)
            continue
        permitted = allowed[key]
        if isinstance(value, list) and isinstance(permitted, list):
            kept = [item for item in value if item in permitted or "*" in permitted]
            if kept:
                final[key] = kept
            if len(kept) < len(value):
                left_out.append(key)
        elif isinstance(permitted, bool) or isinstance(value, bool):
            if permitted is True or permitted == value:
                final[key] = value
            else:
                left_out.append(key)
        else:
            final[key] = value
    return final, left_out


def _same_format_dump(info, path, was_binary):
    with open(path, "wb") as file:
        plistlib.dump(info, file, fmt=plistlib.FMT_BINARY if was_binary else plistlib.FMT_XML)


def rewrite_bundle_ids(app_dir, id_map):
    """Give every app part (the app, each appex, the watch app and its parts) the new bundle id from the map, before
    signing. The plist format stays (a binary plist stays binary). A part whose id is not in the map is an error."""
    folders = []
    for root, dirs, _ in os.walk(app_dir):
        for name in sorted(dirs):
            if name.endswith((".app", ".appex")):
                folders.append(os.path.join(root, name))
    folders.append(app_dir)
    for folder in folders:
        path = os.path.join(folder, "Info.plist")
        if not os.path.isfile(path):
            continue
        raw = open(path, "rb").read()
        info = plistlib.loads(raw)
        old = info.get("CFBundleIdentifier")
        if old not in id_map:
            raise JobError("no_profile", "No signing profile fits " + str(old) + ".")
        info["CFBundleIdentifier"] = id_map[old]
        companion = info.get("WKCompanionAppBundleIdentifier")
        if companion in id_map:
            info["WKCompanionAppBundleIdentifier"] = id_map[companion]
        attributes = (info.get("NSExtension") or {}).get("NSExtensionAttributes")
        if isinstance(attributes, dict) and attributes.get("WKAppBundleIdentifier") in id_map:
            attributes["WKAppBundleIdentifier"] = id_map[attributes["WKAppBundleIdentifier"]]
        _same_format_dump(info, path, raw[:6] == b"bplist")


def list_devices():
    """Every iPhone the phone service knows (cable and Wi-Fi), one entry each; a phone on both is listed as cable.
    One phone that does not answer never fails the list."""
    listing = mux_open()
    known = mux_ask(listing, {"MessageType": "ListDevices"}).get("DeviceList", [])
    listing.close()
    serials = []
    for device in known:
        serial = device.get("Properties", {}).get("SerialNumber")
        if serial and serial not in serials:
            serials.append(serial)
    found = []
    for serial in serials:
        phone = None
        entry = {"udid": serial, "link": "cable", "name": None, "model": None, "systemVersion": None,
                 "developerMode": None, "trusted": False}
        try:
            phone = Phone(serial, any_link=True)  # cable first, so a phone on both links is the cable one
            entry["link"] = "cable" if phone.link == "USB" else "wifi"
            phone.open_lockdown()
            entry.update(trusted=True, name=phone.value("DeviceName"), model=phone.value("ProductType"),
                         systemVersion=phone.value("ProductVersion"),
                         developerMode=phone.value("DeveloperModeStatus", "com.apple.security.mac.amfi"))
        except Exception:
            entry["trusted"] = False
            if entry["name"] is None and phone is None:
                entry["link"] = _link_of(known, serial)
        finally:
            if phone is not None:
                phone.close()
        found.append(entry)
    return found


def _link_of(known, serial):
    links = [d.get("Properties", {}).get("ConnectionType") for d in known if d.get("Properties", {}).get("SerialNumber") == serial]
    return "cable" if "USB" in links else "wifi"


def bundle_parts(app_dir):
    """The app and the parts inside it that carry a profile of their own (app extensions), deepest first."""
    parts = []
    for folder in ("PlugIns", "Extensions"):
        root = os.path.join(app_dir, folder)
        if os.path.isdir(root):
            for name in sorted(os.listdir(root)):
                if name.endswith(".appex"):
                    parts.append(os.path.join(root, name))
    parts.append(app_dir)
    return parts


def sign_app(app_dir, profiles):
    certificate_sha1 = (JOB.get("certificateSha1") or "").lower()
    # The signing identity comes as PEM files (the certificate and its key), or as one .p12 file with a password file.
    arguments = [RCODESIGN, "sign", "--timestamp-url", "none"]
    if JOB.get("identityPem"):
        for name in JOB["identityPem"]:
            arguments += ["--pem-file", os.path.join(WORK, name)]
    else:
        arguments += ["--p12-file", os.path.join(WORK, JOB["identity"]),
                      "--p12-password-file", os.path.join(WORK, JOB["identityPasswordFile"])]
    report = []
    for part in bundle_parts(app_dir):
        info = plistlib.load(open(os.path.join(part, "Info.plist"), "rb"))
        bundle_id, executable = info["CFBundleIdentifier"], info["CFBundleExecutable"]
        profile = profile_for(bundle_id, profiles)
        if profile is None:
            raise JobError("no_profile", "No signing profile fits " + bundle_id + ".")
        serial = JOB.get("deviceSerial")
        devices = profile.get("ProvisionedDevices")
        if serial and devices is not None and serial not in devices:
            raise JobError("phone_not_in_profile", "This iPhone is not registered for " + bundle_id + " in the signing team.")
        if certificate_sha1:
            known = [hashlib.sha1(bytes(certificate)).hexdigest() for certificate in profile.get("DeveloperCertificates", [])]
            if certificate_sha1 not in known:
                raise JobError("identity_not_in_profile", "The signing identity does not belong to the profile of " + bundle_id + ".")
        asked = signature_entitlements(os.path.join(part, executable))
        entitlements, left_out = entitlements_for(bundle_id, asked, profile)
        shutil.copyfile(profile["_path"], os.path.join(part, "embedded.mobileprovision"))
        entitlements_path = os.path.join(SCRATCH, "entitlements-" + bundle_id + ".plist")
        with open(entitlements_path, "wb") as file:
            plistlib.dump(entitlements, file, fmt=plistlib.FMT_XML)
        relative = os.path.relpath(part, app_dir)
        scope = executable if relative == "." else relative
        arguments += ["--entitlements-xml-file", scope + ":" + entitlements_path]
        report.append({"bundle": bundle_id, "profile": profile.get("Name"), "entitlements": sorted(entitlements),
                       "notGranted": left_out, "hadSignature": asked is not None})
    arguments.append(app_dir)
    done = subprocess.run(arguments, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    if done.returncode != 0:
        tail = " ".join(done.stdout.strip().splitlines()[-3:])[:400]
        raise JobError("sign_failed", "The app could not be signed." + ((" " + tail) if JOB.get("debug") else ""))
    return report


MCINSTALL = "com.apple.mobile.MCInstall"
MCINSTALL_WAIT = 40  # seconds: the phone may wait for the person to tap Install, so the read must not hang forever
USER_WORDS = ("user interaction", "userinteraction", "presented to the user", "presented to user", "confirm on", "awaiting user",
              "user approval", "user consent", "needs your approval", "user must", "has been presented")


def mcinstall_ask(phone, request):
    """One MCInstall request. The service takes the same 4-byte-length plist frames as the other lockdown services
    (protocol checked against go-ios mcinstall.go and pymobiledevice3 mobile_config.py, both MIT/permissive).
    Returns (answer, None); or (None, "timeout") when the phone shows a prompt and does not answer in time."""
    connection = phone.service(MCINSTALL)
    try:
        connection.settimeout(MCINSTALL_WAIT)
        plist_send(connection, request)
        try:
            return plist_read(connection), None
        except (socket.timeout, TimeoutError):
            return None, "timeout"
    finally:
        try:
            connection.close()
        except OSError:
            pass


def mcinstall_error_text(answer):
    """The phone's own words from an MCInstall error answer: the ErrorChain's descriptions, else the status."""
    chain = answer.get("ErrorChain") or []
    parts = [str(item.get("LocalizedDescription") or item.get("ErrorDomain") or "") for item in chain if isinstance(item, dict)]
    text = "; ".join(part for part in parts if part)
    return (text or str(answer.get("Error") or answer.get("Status") or "The iPhone refused the profile."))[:300]


def mcinstall_needs_person(answer):
    """True when the error means the person must act on the iPhone (not a hard failure)."""
    chain = answer.get("ErrorChain") or []
    blob = " ".join(str(value) for item in chain if isinstance(item, dict) for value in item.values()).lower()
    blob += " " + str(answer.get("Error") or "").lower() + " " + str(answer.get("Status") or "").lower()
    return any(word in blob for word in USER_WORDS)


def webclip_install(phone, profile_bytes):
    answer, problem = mcinstall_ask(phone, {"RequestType": "InstallProfile", "Payload": profile_bytes})
    if problem:
        return {"ok": True, "status": "awaiting_user", "message": "The iPhone is waiting for you. Tap Install on the iPhone."}
    if answer.get("Status") == "Acknowledged":
        return {"ok": True, "status": "installed"}
    if mcinstall_needs_person(answer):
        return {"ok": True, "status": "awaiting_user", "message": mcinstall_error_text(answer)}
    return {"ok": False, "code": "mcinstall_error", "message": mcinstall_error_text(answer)}


def profile_identifiers(answer):
    found = [str(item) for item in (answer.get("OrderedIdentifiers") or [])]
    metadata = answer.get("ProfileMetadata")
    if isinstance(metadata, dict):
        found += [str(key) for key in metadata if str(key) not in found]
    return found


def profiles_on_phone(phone):
    answer, problem = mcinstall_ask(phone, {"RequestType": "GetProfileList"})
    if problem:
        return {"ok": False, "code": "mcinstall_error", "message": "The iPhone did not answer the profile list."}
    if answer.get("Status") == "Error" or answer.get("ErrorChain"):
        return {"ok": False, "code": "mcinstall_error", "message": mcinstall_error_text(answer)}
    return {"ok": True, "identifiers": profile_identifiers(answer)}


# WINDOWS: the archive steps without the `unzip` and `zip` programs
# ---------------------------------------------------------------------------------------------------------------

def _entry_mode(info):
    """The Unix mode an entry carries (Info-ZIP keeps it in the high 16 bits of the external attributes), or 0."""
    return (info.external_attr >> 16) & 0xFFFF


def _inside(root, path):
    """True when `path` is `root` or lies under it (both real paths)."""
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


# WINDOWS: the failure of an app file with symbolic links when Windows lets this user make none (OWNER APPROVES words).
LINKS_NEED_DEVELOPER_MODE = "links_need_developer_mode"
# At most 160 characters: the brain shows a failure line only when it is one plain sentence of 160 or fewer
# (src/core/rules/sideload-flow/IrisAppleSideloadFlow.ts isPlainSentence).
LINKS_NEED_DEVELOPER_MODE_SENTENCE = ("This app file holds links, and Windows makes links only in Developer Mode. Turn it on in "
                                      "Windows Settings (System, For developers), then try again.")


def unzip_app(zip_path, dest):
    """WINDOWS: `unzip -q -o <zip> -d <dest>`: every entry, symbolic links made as links, Unix modes applied. Gives the
    mode of each path (relative, "/" separated), so `zip_app` can write them back where the file system keeps none.
    SAFETY (integration, wave 6, verify finding F18): no path part may hold ":" (a Windows drive or stream), every
    folder that receives an entry must lie inside the job folder after links are followed, symbolic links are made only
    after every regular entry (as Info-ZIP UnZip does), and a link whose target is absolute or leaves the job folder is
    refused."""
    modes = {}
    links = []
    root = os.path.realpath(dest)
    bad = JobError("bad_app_file", "The app file is not an iPhone app.")
    with zipfile.ZipFile(zip_path) as archive:
        for info in archive.infolist():
            name = info.filename
            parts = [part for part in name.replace("\\", "/").split("/") if part]
            if not parts or ".." in parts or name.startswith("/") or any(":" in part for part in parts):
                raise bad
            target = os.path.join(root, *parts)
            mode = _entry_mode(info)
            modes["/".join(parts)] = mode
            if info.is_dir() or name.endswith("/"):
                os.makedirs(target, exist_ok=True)
                if not _inside(root, os.path.realpath(target)):
                    raise bad
                continue
            os.makedirs(os.path.dirname(target), exist_ok=True)
            if not _inside(root, os.path.realpath(os.path.dirname(target))):
                raise bad
            if stat.S_ISLNK(mode):
                links.append((target, archive.read(info).decode("utf-8")))
                continue
            with archive.open(info) as source, open(target, "wb") as sink:
                shutil.copyfileobj(source, sink, 1 << 20)
            if mode & 0o7777:
                os.chmod(target, mode & 0o7777)
    for target, link in links:
        if not link or link.startswith(("/", "\\")) or ":" in link:
            raise bad
        resolved = os.path.realpath(os.path.join(os.path.dirname(target), link))
        if not _inside(root, resolved) or not _inside(root, os.path.realpath(os.path.dirname(target))):
            raise bad
    if not IS_WINDOWS:
        for target, link in links:
            if os.path.lexists(target):
                os.remove(target)
            os.symlink(link, target)
        return modes
    # WINDOWS (wave 6 machine check, 2026-12-16): Windows follows a relative link only when its target uses "\\"
    # (a "/" target gave EINVAL on open), and a link is a file link or a folder link, fixed when it is made. So the
    # target is written with "\\", and links are made in rounds: a link whose target already exists (maybe through a
    # link of an earlier round) gets that target's kind; the rest become file links. zip_app writes "/" back.
    pending = [(target, link.replace("/", "\\")) for target, link in links]
    while pending:
        later = [(target, link) for target, link in pending
                 if not os.path.exists(os.path.join(os.path.dirname(target), link))]
        ready = [item for item in pending if item not in later] or later
        for target, link in ready:
            if os.path.lexists(target):
                os.remove(target)
            folder = os.path.isdir(os.path.join(os.path.dirname(target), link))
            try:
                os.symlink(link, target, target_is_directory=folder)
            except OSError:
                # A normal user gets WinError 1314 ("A required privilege is not held by the client") for every
                # symbolic link unless Windows Developer Mode is on. One clear code and sentence.
                raise JobError(LINKS_NEED_DEVELOPER_MODE, LINKS_NEED_DEVELOPER_MODE_SENTENCE)
        pending = [item for item in pending if item not in ready]
    return modes


def zip_app(base, folder, zip_path, modes=None):
    """WINDOWS: `cd <base> && zip -q -r -y -1 <zip> <folder>`: folders and files in walk order, links stored as links
    (`-y`), deflate level 1 (`-1`), Unix modes kept. A mode the file system cannot tell (Windows) comes from `modes`."""
    modes = modes or {}

    def add(archive, relative, full):
        info_stat = os.lstat(full)
        mode = info_stat.st_mode
        kept = modes.get(relative.rstrip("/"), 0)
        if IS_WINDOWS and kept and not stat.S_ISLNK(mode):
            # NTFS keeps no Unix mode: the mode the original archive gave this path, with the type the disk has.
            mode = stat.S_IFMT(mode) | (kept & 0o7777)
        elif IS_WINDOWS and not stat.S_ISLNK(mode):
            # 2026-12-20: a path the signer made (_CodeSignature, embedded.mobileprovision) has no original mode, and
            # Python on NTFS says 0o777/0o666. Give it what `zip` on the Mac box gives: folders 0755, files 0644.
            mode = stat.S_IFMT(mode) | (0o755 if stat.S_ISDIR(mode) else 0o644)
        info = zipfile.ZipInfo(relative, date_time=_zip_time(info_stat.st_mtime))
        info.create_system = 3
        info.external_attr = (mode & 0xFFFF) << 16
        if stat.S_ISDIR(mode):
            info.external_attr |= 0x10
            archive.writestr(info, b"")
        elif stat.S_ISLNK(mode):
            link = os.readlink(full)
            if IS_WINDOWS:  # WINDOWS: unzip_app made the target with "\\"; the archive keeps the Unix "/"
                link = link.replace("\\", "/")
            archive.writestr(info, link.encode("utf-8"))
        else:
            info.compress_type = zipfile.ZIP_DEFLATED
            with open(full, "rb") as source, archive.open(info, "w") as sink:
                shutil.copyfileobj(source, sink, 1 << 20)

    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=1) as archive:
        start = os.path.join(base, folder)
        add(archive, folder + "/", start)
        for current, folders, files in os.walk(start):
            folders.sort()
            for name in sorted(folders):
                full = os.path.join(current, name)
                relative = os.path.relpath(full, base).replace(os.sep, "/")
                if os.path.islink(full):
                    add(archive, relative, full)
                else:
                    add(archive, relative + "/", full)
            folders[:] = [name for name in folders if not os.path.islink(os.path.join(current, name))]
            for name in sorted(files):
                full = os.path.join(current, name)
                add(archive, os.path.relpath(full, base).replace(os.sep, "/"), full)


def _zip_time(seconds):
    import time
    moment = time.localtime(max(seconds, 315532800))
    return moment[:6]


def main():
    global JOB
    JOB = json.load(open(os.path.join(WORK, "job.json")))
    shutil.rmtree(SCRATCH, ignore_errors=True)
    os.makedirs(SCRATCH, exist_ok=True)
    result = {"ok": False}
    phone = None
    try:
        action = JOB.get("action", "sideload")
        wanted = JOB.get("serial") or JOB.get("deviceSerial")
        if action == "devices":
            result["devices"] = list_devices()
            result["ok"] = True
            say("devices", count=len(result["devices"]))  # a count only: never a udid or a name
            return 0

        if action == "probe":
            phone = Phone(wanted)
            phone.open_lockdown()
            result.update(link=phone.link, system=phone.value("ProductVersion"), model=phone.value("ProductType"),
                          # The name the person gave the iPhone: for the page's "<name> connected" line. Never printed.
                          deviceName=phone.value("DeviceName"),
                          developerMode=phone.value("DeveloperModeStatus", "com.apple.security.mac.amfi"),
                          installed=is_installed(phone, JOB["bundleId"]) if JOB.get("bundleId") else None)
            # The state check of the app pages: one question for every app Iris knows, and the answer names only those.
            if JOB.get("bundleIds"):
                asked = [str(bundle_id) for bundle_id in JOB["bundleIds"]][:200]
                found = installed_apps(phone, asked)
                result["installedByBundleId"] = {bundle_id: found.get(bundle_id) for bundle_id in asked}
            result["ok"] = True
            say("probe", link=phone.link, system=result["system"], asked=len(JOB.get("bundleIds") or []),
                found=len([value for value in (result.get("installedByBundleId") or {}).values() if value]))
            return 0

        if action == "webclip":
            path = os.path.join(WORK, "profile.mobileconfig")
            if not os.path.isfile(path):
                raise JobError("no_profile_file", "Iris did not give the box a profile file.")
            profile_bytes = open(path, "rb").read()
            say("phone", fraction=0.0)
            phone = Phone(wanted)
            phone.open_lockdown()
            say("profile", fraction=0.5)
            result.update(webclip_install(phone, profile_bytes))
            return 0 if result.get("ok") else 1

        if action == "profiles":
            phone = Phone(wanted)
            phone.open_lockdown()
            result.update(profiles_on_phone(phone))
            say("profiles", count=len(result.get("identifiers") or []))
            return 0 if result.get("ok") else 1

        if action == "appTrust":
            # 2026-12-16: reads one fact of one app's record on the iPhone, "ProfileValidated". Read only. The card's
            # Trust step watches it: a change from false to true says the person tapped Trust for the Apple ID.
            phone = Phone(wanted)
            phone.open_lockdown()
            proxy = phone.service("com.apple.mobile.installation_proxy")
            plist_send(proxy, {"Command": "Lookup", "ClientOptions": {"BundleIDs": [str(JOB["bundleId"])], "ReturnAttributes": [
                "CFBundleIdentifier", "ProfileValidated"]}})
            found = {}
            while True:
                answer = plist_read(proxy)
                found.update(answer.get("LookupResult") or {})
                if answer.get("Error") or answer.get("Status") == "Complete":
                    break
            proxy.close()
            record = found.get(str(JOB["bundleId"]))
            result["installed"] = record is not None
            result["profileValidated"] = (record or {}).get("ProfileValidated")
            result["ok"] = True
            say("appTrust")
            return 0

        if action == "showDeveloperMode":
            # 2026-12-16: asks the iPhone to show the "Developer Mode" row in Settings, Privacy & Security. On an
            # iPhone that never had a developer app, iOS hides that row. This only shows the row: it turns nothing
            # on, and the person still uses the switch, Restart and Turn On. The iPhone's service is
            # "com.apple.amfi.lockdown" and the request is one plist with action 0.
            phone = Phone(wanted)
            phone.open_lockdown()
            connection = phone.service("com.apple.amfi.lockdown")
            plist_send(connection, {"action": 0})
            answer = plist_read(connection)
            connection.close()
            if answer.get("Error") or not answer.get("success", True):
                raise JobError("developer_mode_row", "The iPhone did not show the Developer Mode row.")
            result["ok"] = True
            say("showDeveloperMode")
            return 0

        if action == "sideload":
            # The phone comes first: with no phone, or a phone the profiles do not name, nothing else is worth doing.
            say("phone", fraction=0.0)
            phone = Phone(wanted)
            phone.open_lockdown()
            JOB["deviceSerial"] = phone.serial
            result.update(link=phone.link, system=phone.value("ProductVersion"))
            say("phone", fraction=1.0, link=phone.link, system=result["system"])

        say("unpack", fraction=0.0)
        unpacked = os.path.join(SCRATCH, "app")
        os.makedirs(unpacked)
        if IS_WINDOWS:  # WINDOWS: no `unzip` program; zipfile gives the same files, links and modes
            modes = unzip_app(os.path.join(WORK, JOB["ipa"]), unpacked)
        else:
            subprocess.run(["unzip", "-q", "-o", os.path.join(WORK, JOB["ipa"]), "-d", unpacked], check=True)
        payload = os.path.join(unpacked, "Payload")
        apps = [name for name in os.listdir(payload) if name.endswith(".app")] if os.path.isdir(payload) else []
        if len(apps) != 1:
            raise JobError("bad_app_file", "The app file is not an iPhone app.")
        app_dir = os.path.join(payload, apps[0])
        if JOB.get("bundleIdMap"):
            rewrite_bundle_ids(app_dir, dict(JOB["bundleIdMap"]))
        info = plistlib.load(open(os.path.join(app_dir, "Info.plist"), "rb"))
        bundle_id = info["CFBundleIdentifier"]
        result.update(bundleId=bundle_id, version=info.get("CFBundleShortVersionString"), build=info.get("CFBundleVersion"))
        say("unpack", fraction=1.0, bundle=bundle_id, version=result["version"])

        say("sign", fraction=0.0)
        profiles = [read_profile(os.path.join(WORK, name)) for name in JOB["profiles"]]
        result["signed"] = sign_app(app_dir, profiles)
        say("sign", fraction=0.7)
        signed_ipa = os.path.join(SCRATCH, "signed.ipa")
        if IS_WINDOWS:  # WINDOWS: no `zip` program; the same archive as `zip -q -r -y -1` (links kept, fast deflate)
            zip_app(unpacked, "Payload", signed_ipa, modes)
        else:
            subprocess.run(["zip", "-q", "-r", "-y", "-1", signed_ipa, "Payload"], cwd=unpacked, check=True)
        if JOB.get("keepSignedApp"):
            shutil.copyfile(signed_ipa, os.path.join(WORK, "signed.ipa"))
        say("sign", fraction=1.0, parts=len(result["signed"]))

        if action == "sign":
            result["ok"] = True
            return 0

        install_on_phone(phone, signed_ipa, bundle_id)
        result["installed"] = is_installed(phone, bundle_id)
        result["ok"] = result["installed"] is not None
        if not result["ok"]:
            raise JobError("not_on_phone", "The iPhone said the install ended, but the app is not on it.")
        return 0
    except JobError as error:
        result.update(ok=False, code=error.code, message=error.message)
    except subprocess.CalledProcessError as error:
        result.update(ok=False, code="tool_failed", message="A step in the Linux box failed (" + os.path.basename(str(error.cmd[0])) + ").")
    except (OSError, ssl.SSLError, struct.error, KeyError, ValueError) as error:
        result.update(ok=False, code="box_error_" + type(error).__name__,
                      message="The Linux box could not finish the job." + ((" " + str(error)[:300]) if JOB.get("debug") else ""))
    finally:
        if phone is not None:
            phone.close()
        with open(os.path.join(WORK, "result.json"), "w") as file:
            json.dump(result, file)
        say("done" if result.get("ok") else "failed", **{key: result[key] for key in ("code", "message", "bundleId", "version") if key in result})
    return 1


if __name__ == "__main__":
    sys.exit(main())
