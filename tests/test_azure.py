"""The Azure demo's scripts, with a stand-in for Azure. Nothing here reaches the real one."""
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from nova_intelligence import key_check, releases
from tests.test_releases import ReleaseBase

FOLDER = Path(__file__).parents[1] / "deploy" / "azure"
WINDOWS = os.path.join(os.environ.get("SystemRoot", ""), "System32", "WindowsPowerShell", "v1.0",
                       "powershell.exe")
SHELLS = [path for path in (WINDOWS, shutil.which("pwsh")) if path and os.path.isfile(path)]
# Every call is written down, and answered from a list. Nothing is started.
STAND_IN = r"""
$ErrorActionPreference = 'Stop'
$global:Set = Get-Content -Raw '@FOLDER@\set.json' | ConvertFrom-Json
$global:Typed = [Collections.Queue]@($Set.typed)
$global:Exists = $Set.exists
function global:az {
    $said = $args -join ' '
    Add-Content -Encoding UTF8 '@FOLDER@\calls.txt' (ConvertTo-Json -Compress @($args | ForEach-Object { "$_" }))
    $global:LASTEXITCODE = 0
    if ($Set.fails -and $said -match $Set.fails) { $global:LASTEXITCODE = 1; return }
    if ($said -match '^group create') { $global:Exists = $true }
    if ($said -match '^group delete' -and -not $Set.stays) { $global:Exists = $false }
    switch -Regex ($said) {
        '^group exists' { "$Exists".ToLower() }
        '^group show' { $Set.tag }
        '^account show .*--query id' { '0a1b2c3d-0000-1111-2222-333344445555' }
        '^account show .*json' { '{', '"name": "Made-up subscription"', '}' }
        '^network nsg rule list' { $Set.open }
        '^vm list-skus' { $Set.sizes }
        'generate-sas' { 'sv=1&sp=r&sig=a%2Bb%3D' }
        'get-instance-view' { $Set.power }
        '^resource list' { 'nova-demo  a server' }
        'run-command' {
            $script = ($args | Where-Object { $_ -like '@*nova-demo-*' }).Substring(1)
            Copy-Item $script '@FOLDER@\sent.ps1'
            if ($Set.took) { "NOVA-RECEIVED $((Get-FileHash '@FOLDER@\nova-0.1.0.zip').Hash)" } else { 'an error' }
        }
    }
}
function global:Read-Host { if ($Typed.Count) { $Typed.Dequeue() } else { throw 'nobody is there' } }
function global:Invoke-RestMethod {
    if ($Set.offline) { throw 'no answer' }
    Set-Content '@FOLDER@\asked.txt' "$args"
    [pscustomobject]@{ Items = @(
        [pscustomobject]@{ productName = 'Virtual Machines X Series'; skuName = 'X'; retailPrice = 0.01 }
        [pscustomobject]@{ productName = 'X Series Cloud Services'; skuName = 'X'; retailPrice = 0.02 }
        [pscustomobject]@{ productName = 'Virtual Machines X Series Windows'; skuName = 'X Spot'; retailPrice = 0.03 }
        [pscustomobject]@{ productName = 'Virtual Machines X Series Windows'; skuName = 'X'; retailPrice = 0.5 }) }
}
$with = @{}
$Set.args.PSObject.Properties | ForEach-Object { $with[$_.Name] = $_.Value }
try { & '@SCRIPT@' @with } catch { Write-Host "ERROR: $_"; exit 3 }
"""


def run(shell, script, *args, **env):
    kept = {k: v for k, v in os.environ.items() if not k.upper().endswith("_KEY")
            and k.upper() != "PSMODULEPATH"}
    done = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
                           "-File", str(script), *args], stdin=subprocess.DEVNULL,
                          stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=100,
                          env={**kept, **env})
    return done.returncode, done.stdout.decode("utf-8", "replace")


@unittest.skipUnless(os.name == "nt", "NOVA acts on Windows only")
class TestDemo(unittest.TestCase):
    shell = WINDOWS

    def setUp(self):
        top = tempfile.TemporaryDirectory()
        self.addCleanup(top.cleanup)
        self.top = Path(os.path.realpath(top.name))
        self.zip = self.top / "nova-0.1.0.zip"
        self.zip.write_bytes(b"a made-up release")

    def demo(self, action, code=0, file=None, typed=(), **given):
        for name in ("calls.txt", "sent.ps1"):
            if (self.top / name).exists():
                (self.top / name).unlink()
        args = {"Action": action, **given.pop("args", {})}
        if action in ("deploy", "send"):
            args["File"] = str(file or self.zip)
        (self.top / "set.json").write_text(json.dumps({
            "typed": list(typed), "exists": action != "deploy", "tag": "made-by-nova-demo",
            "open": "0", "sizes": "1", "power": "VM deallocated", "took": True, "fails": None, "stays": False,
            "offline": False, **given, "args": args}))
        text = STAND_IN.replace("@FOLDER@", str(self.top)).replace(
            "@SCRIPT@", str(FOLDER / "nova-demo.ps1"))
        (self.top / "run.ps1").write_text(text)
        got, self.out = run(self.shell, self.top / "run.ps1")
        calls = self.top / "calls.txt"
        self.calls = [json.loads(line) for line in calls.read_text(
            encoding="utf-8-sig").splitlines()] if calls.exists() else []
        self.assertEqual(got, code, self.out)
        self.changed = [" ".join(call[:3]) for call in self.calls if call[1] not in (
            "exists", "show", "list", "list-skus", "get-instance-view") and call[:2] != ["network", "nsg"]]

    def call(self, *start):
        found = [call for call in self.calls if call[:len(start)] == list(start)]
        self.assertEqual(len(found), 1, start)
        return found[0]

    def value(self, call, name):
        return call[call.index(name) + 1]

    def test_making_it(self):
        self.demo("deploy", typed=["yes"])
        self.assertIn("GBP 0.5000 an hour while it runs, so GBP 12.00 for a day", self.out)
        self.assertIn("'Made-up subscription'", self.out)
        asked = (self.top / "asked.txt").read_text()
        self.assertIn("currencyCode='GBP'&$filter=armRegionName%20eq%20", asked)
        self.assertEqual(self.changed, [
            "group create --name", "vm create --resource-group", "vm auto-shutdown --resource-group",
            "storage account create", "storage container create", "storage blob upload",
            "storage blob generate-sas", "vm run-command invoke", "storage blob delete"])
        made = self.call("vm", "create")
        self.assertEqual([self.value(made, n) for n in (
            "--nsg-rule", "--size", "--location", "--os-disk-delete-option", "--security-type")],
            ["NONE", "Standard_B2as_v2", "denmarkeast", "Delete", "TrustedLaunch"])
        self.assertFalse([word for call in self.calls for word in call if "password" in word
                          and word not in ("password",)])  # Azure asks for it itself
        self.assertEqual(self.value(self.call("vm", "auto-shutdown"), "--time"), "2200")
        self.assertEqual(self.value(self.call("group", "create"), "--tags"),
                         "purpose=made-by-nova-demo")
        # Everything is in the one group.
        for call in self.calls:
            if "--resource-group" in call:
                self.assertEqual(self.value(call, "--resource-group"), "nova-demo")

    def test_a_size_that_is_not_offered_makes_nothing(self):
        for sizes in ("0", "", None):
            with self.subTest(sizes):
                self.demo("deploy", code=3, typed=["yes"], sizes=sizes,
                          args={"Location": "germanywestcentral"})
                self.assertEqual(self.changed, [])
                self.assertIn("in germanywestcentral to this subscription. Nothing was made", self.out)
        self.demo("deploy", code=3, typed=["yes"], fails="^vm list-skus")
        self.assertEqual(self.changed, [])

    def test_how_the_release_is_sent(self):
        self.demo("send")
        store = self.call("storage", "account", "create")
        self.assertRegex(self.value(store, "--name"), r"^[a-z0-9]{3,24}$")
        self.assertEqual([self.value(store, n) for n in (
            "--allow-blob-public-access", "--https-only", "--min-tls-version")],
            ["false", "true", "TLS1_2"])
        self.assertEqual(self.value(self.call("storage", "container"), "--public-access"), "off")
        sas = self.call("storage", "blob", "generate-sas")
        self.assertEqual(self.value(sas, "--permissions"), "r")
        self.assertRegex(self.value(sas, "--expiry"), r"^\d{4}-\d\d-\d\dT\d\d:\d\dZ$")
        self.assertIn("--https-only", sas)
        script = Path(self.value(self.call("vm", "run-command"), "--scripts")[1:])
        self.assertFalse(script.exists())  # it held the address
        self.assertNotIn("sig=", self.out)

    def test_what_the_server_does_with_it(self):
        """The script that Azure would run there, with a stand-in for the download."""
        self.demo("send")
        text = (self.top / "sent.ps1").read_text()
        self.assertNotRegex(text, "@[A-Z]+@")
        self.assertRegex(text, r"-Uri 'https://novademo[0-9a-f]{16}\.blob\.core\.windows\.net/"
                               r"files/nova-0\.1\.0\.zip\?sv=1&sp=r&sig=a%2Bb%3D'")
        there = self.top / "server"
        for arrives, good in ((self.zip, True), (self.top / "set.json", False)):
            fake = "function Invoke-WebRequest {{ Copy-Item '{}' $args[-1] }}\n".format(arrives)
            (self.top / "there.ps1").write_text(fake + text.replace("C:\\nova-demo", str(there)))
            code, out = run(WINDOWS, self.top / "there.ps1")
            self.assertEqual((code == 0, "NOVA-RECEIVED" in out), (good, good), out)
            self.assertEqual(sorted(p.name for p in there.iterdir()),
                             ["install.ps1", "nova-0.1.0.zip"] if good else [])
            if good:
                self.assertEqual((there / "install.ps1").read_bytes(),
                                 (FOLDER / "install.ps1").read_bytes())
            shutil.rmtree(there)

    def test_nothing_is_made_without_a_yes(self):
        for typed in ((), ("",), ("y",), ("YES",)):
            self.demo("deploy", typed=typed, code=3)
            self.assertEqual(self.changed, [])
        self.demo("deploy", typed=["yes"], exists=True, code=3)
        self.assertEqual(self.changed, [])
        self.demo("deploy", typed=["no"], offline=True, code=3)
        self.assertIn("could not be looked up", self.out)

    def test_what_is_not_a_release(self):
        for name in ("other.zip", "nova-1.zip", "nova-0.1.0.zip.txt", "nova-0.1.0'.zip"):
            (self.top / name).write_bytes(b"x")
            self.demo("send", file=self.top / name, code=3)
            self.assertEqual(self.calls, [])
        self.demo("send", file=self.top / "nova-9.9.9.zip", code=3)
        for bad in ({"Location": "uk'south"}, {"Size": "B2"}, {"ShutdownAt": "2500"}):
            self.demo("deploy", args=bad, typed=["yes"], code=3)
            self.assertEqual(self.calls, [])

    def test_a_problem_on_the_way(self):
        self.demo("deploy", typed=["yes"], fails="^vm create", code=3)
        self.assertIn("can cost money. Delete it", self.out)
        self.assertEqual(self.changed[-1], "vm create --resource-group")
        self.demo("deploy", typed=["yes"], open="1", code=3)
        self.assertIn("take connections from outside", self.out)
        self.assertNotIn("vm run-command invoke", self.changed)
        self.demo("send", took=False, code=3)
        self.assertIn("did not take the release", self.out)
        self.assertEqual(self.changed[-1], "storage blob delete")

    def test_only_its_own_group(self):
        for action in ("send", "status", "stop", "start", "delete"):
            self.demo(action, tag="", typed=["delete"], code=3)
            self.assertEqual(self.changed, [], action)
            self.assertIn("left alone", self.out)

    def test_switching_it_off(self):
        self.demo("stop")
        self.assertEqual(self.changed, ["vm deallocate --resource-group"])
        self.demo("stop", power="VM stopped", code=3)
        self.assertIn("still costs money", self.out)
        self.demo("start")
        self.assertEqual(self.changed, ["vm start --resource-group"])
        for typed in ((), ("yes",), ("Delete",)):
            self.demo("delete", typed=typed, code=3)
            self.assertEqual(self.changed, [])
        self.demo("delete", typed=["delete"])
        self.assertEqual(self.changed, ["group delete --name"])
        self.assertEqual(self.value(self.call("group", "delete"), "--name"), "nova-demo")
        self.assertIn("a server", self.out)
        self.demo("delete", typed=["delete"], stays=True, code=3)
        self.assertIn("still cost money", self.out)

    def test_status(self):
        self.demo("status")
        self.assertIn("VM deallocated", self.out)
        self.demo("status", exists=False)
        self.assertIn("Nothing of it exists", self.out)
        self.assertEqual(self.changed, [])


@unittest.skipUnless(len(SHELLS) > 1, "needs PowerShell 7, which GitHub has")
class TestDemoInCloudShell(TestDemo):
    """Cloud Shell has the newer PowerShell."""

    shell = SHELLS[-1] if SHELLS else None


class TestInstalling(ReleaseBase):
    def install(self, *args, code=0):
        got, self.out = run(WINDOWS, FOLDER / "install.ps1", "-From", self.data, "-Python",
                            sys.executable, *args, USERPROFILE=self.user, HOME=self.user,
                            # With a made-up home, it would put this in the current folder.
                            PSModuleAnalysisCachePath=os.path.join(self.data, "modules"))
        self.assertEqual(got, code, self.out)

    def pack(self, version, commit):
        """What GitHub would have built from one commit, and what was not installed yet."""
        shutil.rmtree(self.to_spoil(version))
        self.addCleanup(Path(self.home, "releases", version).mkdir, exist_ok=True)
        key_check.git(self.project, "checkout", "-q", "--detach", commit)
        try:
            releases.pack(self.data, str(self.project))
        finally:
            key_check.git(self.project, "checkout", "-q", "-f", self.branch)

    def setUp(self):
        super().setUp()
        self.branch = key_check.git(self.project, "rev-parse", "--abbrev-ref",
                                    "HEAD").decode().strip()

    def runs(self):
        return [releases.installed(copy) for copy in ("testing", "production")]

    def test_the_first_an_update_and_the_way_back(self):
        self.pack("0.1.0", "HEAD~2")
        self.install()
        self.assertEqual(self.runs(), ["0.1.0", "0.1.0"])
        self.assertIn("--dashboard --env production", self.out)
        self.remember("made up", "production")
        self.pack("0.2.0", "HEAD~1")
        self.install()
        self.assertEqual(self.runs(), ["0.2.0", "0.2.0"])
        self.install("-Back")
        self.assertEqual(self.runs(), ["0.2.0", "0.1.0"])
        self.assertEqual(self.notes(self.place("production")), ["made up"])
        self.assertEqual(self.python("--memories", "--env", "production"), 0, self.err)
        self.assertIn("version 0.1.0", self.out)
        self.install()  # and forward again, though testing has it already
        self.assertEqual(self.runs(), ["0.2.0", "0.2.0"])
        self.assertEqual([p.name for p in Path(self.home, "releases").iterdir()
                          if p.name.startswith(".new")], [])

    def test_a_release_that_does_not_start(self):
        self.pack("0.1.0", "HEAD~2")
        self.install()
        self.pack("0.3.0", "HEAD")
        self.install(code=1)
        self.assertEqual(self.runs(), ["0.1.0", "0.1.0"])

    def test_nothing_was_sent(self):
        Path(self.data, "nova-x.zip").write_bytes(b"x")
        self.install(code=1)
        self.assertIn("no release", self.out)


class TestText(unittest.TestCase):
    def test_python_must_be_signed(self):
        """Not tried for real, as that would install it."""
        text = (FOLDER / "install.ps1").read_text(encoding="utf-8")
        check, start = text.index("Get-AuthenticodeSignature $file"), text.index("Start-Process")
        self.assertLess(check, start)
        self.assertIn("-ne 'Valid'", text[check:start])
        self.assertIn("throw", text[check:start])

    def test_only_these_places_and_no_secrets(self):
        for path in FOLDER.iterdir():
            text = path.read_text(encoding="utf-8")
            self.assertEqual(text, text.encode("ascii", "ignore").decode()
                             if path.suffix == ".ps1" else text)  # older PowerShells misread more
        used = set(re.findall(r"https://([^/'\"\s$)]+)", "".join(
            p.read_text(encoding="utf-8") for p in FOLDER.glob("*.ps1"))))
        self.assertEqual(used, {"prices.azure.com", "azure.microsoft.com", "www.python.org"})


if __name__ == "__main__":
    unittest.main()
