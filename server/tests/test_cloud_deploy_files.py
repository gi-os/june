"""The cloud-init file for June on a rented machine (server/deploy/cloud/cloud-init.yaml).

It is the one file the owner pastes into a cloud provider, so these checks are about what it
must never do: open a port to the world besides the tunnel's, carry a key or a real address,
or let June listen on anything but this machine. YAML is not in the server's dependencies, so
a small reader here handles the part of YAML the file uses (block maps, block lists, `|` text,
quoted and plain words) and refuses anything else.
"""

import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[2]
CLOUD = REPO / "server" / "deploy" / "cloud" / "cloud-init.yaml"
DOCS = [REPO / "server" / "docs" / "network.md", REPO / "server" / "docs" / "own-cloud.md"]
KEY = re.compile(r"(?i)[A-Za-z0-9+/]{43}=")
KEY_BLOCKS = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----|\btskey-|\bsk-ant-|\bghp_|\bgithub_pat_")
ADDRESS = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[A-Za-z]{2,}")
KEY_LINE = re.compile(r"\bssh-(?:ed25519|rsa)\s+(?!REPLACE_ME\b)\S+|\becdsa-sha2-\S+\s+(?!REPLACE_ME\b)\S+")


class NotYaml(ValueError):
    pass


def read_yaml(text: str):
    """The block-style YAML subset the cloud-init file uses. Anything else is an error."""
    lines = text.split("\n")
    for number, line in enumerate(lines, 1):
        if "\t" in line[: len(line) - len(line.lstrip())]:
            raise NotYaml(f"line {number}: a tab in the indentation")
    state = {"at": 0}

    def skip() -> None:
        while state["at"] < len(lines) and (not lines[state["at"]].strip() or lines[state["at"]].lstrip().startswith("#")):
            state["at"] += 1

    def indent_of(line: str) -> int:
        return len(line) - len(line.lstrip(" "))

    def scalar(word: str):
        word = word.strip()
        if word[:1] in "{[&*!>|%@`":
            raise NotYaml(f"not supported here: {word[:20]!r}")
        if word[:1] == "'" and word[-1:] == "'" and len(word) >= 2:
            return word[1:-1].replace("''", "'")
        if word[:1] == '"' and word[-1:] == '"' and len(word) >= 2:
            return word[1:-1].replace('\\"', '"').replace("\\\\", "\\")
        if " #" in word:
            raise NotYaml(f"a comment after a value: {word[:30]!r}")
        if word in ("true", "false"):
            return word == "true"
        if re.fullmatch(r"-?\d+", word):
            return int(word)
        if word.startswith(("'", '"')):
            raise NotYaml(f"an unclosed quote: {word[:30]!r}")
        return word

    pair = re.compile(r"^([A-Za-z_][\w.-]*):(?: +(.*))?$")

    def block_text(parent: int) -> str:
        body: list[str] = []
        while state["at"] < len(lines):
            line = lines[state["at"]]
            if line.strip() and indent_of(line) <= parent:
                break
            body.append(line)
            state["at"] += 1
        while body and not body[-1].strip():
            body.pop()
        first = next((indent_of(line) for line in body if line.strip()), 0)
        return "\n".join(line[first:] if line.strip() else "" for line in body) + "\n"

    def node(indent: int):
        skip()
        if state["at"] >= len(lines):
            raise NotYaml("the file ends where a value should be")
        line = lines[state["at"]]
        if indent_of(line) != indent:
            raise NotYaml(f"line {state['at'] + 1}: expected indent {indent}")
        return sequence(indent) if line.lstrip().startswith("- ") or line.strip() == "-" else mapping(indent)

    def sequence(indent: int) -> list:
        items = []
        while True:
            skip()
            if state["at"] >= len(lines):
                return items
            line = lines[state["at"]]
            if indent_of(line) != indent or not (line.lstrip().startswith("- ") or line.strip() == "-"):
                if indent_of(line) > indent:
                    raise NotYaml(f"line {state['at'] + 1}: indented too far")
                return items
            item = line.lstrip()[2:].strip()
            if not item:
                state["at"] += 1
                items.append(node(indent + 2))
            elif pair.match(item) and not item.startswith(("'", '"')):
                lines[state["at"]] = " " * (indent + 2) + item  # the dash's item is a map that starts here
                items.append(mapping(indent + 2))
            else:
                state["at"] += 1
                items.append(scalar(item))

    def mapping(indent: int) -> dict:
        result: dict = {}
        while True:
            skip()
            if state["at"] >= len(lines):
                return result
            line = lines[state["at"]]
            if indent_of(line) < indent:
                return result
            if indent_of(line) > indent:
                raise NotYaml(f"line {state['at'] + 1}: indented too far")
            found = pair.match(line.strip())
            if not found or line.lstrip().startswith("- "):
                if line.lstrip().startswith("- "):
                    return result
                raise NotYaml(f"line {state['at'] + 1}: not a key: {line.strip()[:30]!r}")
            key, rest = found.group(1), (found.group(2) or "").strip()
            if key in result:
                raise NotYaml(f"line {state['at'] + 1}: {key} twice")
            state["at"] += 1
            if rest in ("|", "|-"):
                text = block_text(indent)
                result[key] = text if rest == "|" else text.rstrip("\n")
            elif rest:
                result[key] = scalar(rest)
            else:
                skip()
                result[key] = node(indent_of(lines[state["at"]])) if state["at"] < len(lines) and indent_of(lines[state["at"]]) > indent else None

    first = next((line for line in lines if line.strip()), "")
    if first.strip() != "#cloud-config":
        raise NotYaml("a cloud-init file must start with #cloud-config")
    value = node(0)
    skip()
    if state["at"] < len(lines):
        raise NotYaml(f"line {state['at'] + 1}: left over")
    return value


@pytest.fixture(scope="module")
def text() -> str:
    return CLOUD.read_text()


@pytest.fixture(scope="module")
def cloud(text):
    return read_yaml(text)


@pytest.fixture(scope="module")
def files(cloud) -> dict[str, dict]:
    return {entry["path"]: entry for entry in cloud["write_files"]}


@pytest.fixture(scope="module")
def script(files) -> str:
    return files["/usr/local/sbin/june-cloud"]["content"]


def test_the_reader_refuses_what_it_does_not_know():
    for bad in ("#cloud-config\na: {b: 1}\n", "#cloud-config\na: &x 1\n", "#cloud-config\na: b # c\n", "a: 1\n", "#cloud-config\na: 1\na: 2\n"):
        with pytest.raises(NotYaml):
            read_yaml(bad)
    assert read_yaml("#cloud-config\na: 1\nb:\n  - x: 'y'\n    z: |\n      one\n\n      two\n  - w\n") == {
        "a": 1,
        "b": [{"x": "y", "z": "one\n\ntwo\n"}, "w"],
    }


def test_it_is_cloud_init_with_the_parts_we_rely_on(cloud, files):
    assert text_starts_with_header()
    assert {"users", "write_files", "runcmd", "packages"} <= set(cloud)
    assert cloud["runcmd"] == ["/usr/local/sbin/june-cloud setup"]
    for path in ("/etc/june-cloud/settings", "/etc/june-cloud/allowed_signers", "/etc/systemd/system/june.service", "/usr/local/sbin/june-cloud"):
        assert path in files, path
    for entry in files.values():
        assert entry["owner"] == "root:root"
        assert re.fullmatch(r"0[0-7]{3}", entry["permissions"])
        assert not int(entry["permissions"], 8) & 0o002, f"{entry['path']} can be written by anyone"


def text_starts_with_header() -> bool:
    return CLOUD.read_text().startswith("#cloud-config\n")


def test_it_fits_a_providers_user_data_box():
    assert len(CLOUD.read_bytes()) < 16 * 1024  # the smallest limit among the big providers


def test_the_users(cloud):
    users = {user["name"]: user for user in cloud["users"]}
    assert set(users) == {"june", "admin"}
    june = users["june"]
    assert "root" not in june["name"]
    assert june["lock_passwd"] is True
    assert "sudo" not in june and "ssh_authorized_keys" not in june and "groups" not in june
    admin = users["admin"]
    assert admin["lock_passwd"] is True
    assert admin["ssh_authorized_keys"] == ["REPLACE_ME"]


def test_ssh_is_keys_only_for_the_administrator(files):
    config = files["/etc/ssh/sshd_config.d/10-june.conf"]["content"]
    for line in ("PasswordAuthentication no", "PermitRootLogin no", "AllowUsers admin"):
        assert line in config.splitlines()


def test_the_firewall_opens_nothing_to_the_world_but_the_tunnel(script):
    assert re.search(r"^\s*ufw default deny incoming$", script, re.M)
    assert re.search(r"^\s*ufw --force enable$", script, re.M)
    allowed = re.findall(r"^\s*ufw (?:allow|limit|route|insert)\b.*$", script, re.M)
    assert allowed, "no firewall rules at all"
    world = []
    for rule in allowed:
        rule = rule.strip()
        if rule == 'ufw allow "$WG_PORT/udp"':
            continue  # the tunnel's own port
        if re.fullmatch(r"ufw allow in on wg0 to any port (?:22|443) proto tcp", rule):
            continue  # reached only through the tunnel
        world.append(rule)
    assert world == [], f"open to the world: {world}"
    assert "ufw disable" not in script and "iptables" not in script
    assert "ufw default allow incoming" not in script
    assert script.index("ufw --force enable") < script.index("apt-get install"), "the firewall must come before the packages"


def test_only_the_tunnels_udp_port_is_a_number_anyone_can_set(files):
    settings = files["/etc/june-cloud/settings"]["content"]
    assert re.search(r"^WG_PORT=\d{2,5}$", settings, re.M)


def test_the_https_front_listens_on_the_tunnel_address_only(files):
    conf = files["/etc/june-cloud/nginx.conf.in"]["content"]
    listens = re.findall(r"^\s*listen\s+(\S+?)\s*(?:ssl)?\s*;", conf, re.M)
    assert listens == ["@TUNNEL_IP@:443"], listens
    assert "proxy_pass http://127.0.0.1:8787;" in conf
    # without these two June would think every request came from this machine
    assert "proxy_set_header X-Forwarded-Proto https;" in conf
    assert "proxy_set_header X-Forwarded-For $remote_addr;" in conf
    assert "listen 80" not in conf and "0.0.0.0" not in conf


def test_june_listens_on_this_machine_only(files, script):
    unit = files["/etc/systemd/system/june.service"]["content"]
    start = next(line for line in unit.splitlines() if line.startswith("ExecStart="))
    assert "--host 127.0.0.1" in start
    assert "User=june" in unit and "User=root" not in unit
    assert "WorkingDirectory=/var/lib/june/.june" in unit and "Environment=JUNE_HOME=/var/lib/june/.june" in unit
    for text in (unit, script):
        assert "0.0.0.0" not in text.replace("listen 80", "")


def test_the_settings_are_read_never_run(script):
    assert not re.search(r"^\s*(?:\.|source)\s+[\"$]", script, re.M), "the settings file must not be run as a script"
    assert "eval " not in script


def test_a_release_is_checked_before_anything_from_it_runs(script):
    release = script[script.index("release() {") : script.index("configure() {")]
    assert release.index("verify-tag") < release.index("install.sh")
    assert "refs/tags/" in release  # a branch with a tag's name is not a release
    assert "JUNE_ALLOWED_SIGNERS=" in release and "JUNE_SKIP_SETUP=1" in release
    # the commit that was checked is installed, not the tag's name, which could move in between
    assert 'commit="$(git -C "$work/june" rev-parse "$tag^{commit}")"' in release
    assert release.index("verify-tag") < release.index("rev-parse \"$tag^{commit}\"") < release.index("install.sh")
    assert 'JUNE_REF="$commit"' in release and 'JUNE_REF="$tag"' not in release
    assert "curl" not in release and "| sh" not in script and "|sh" not in script


def test_the_script_is_valid_shell(script, tmp_path):
    sh = shutil.which("sh")
    if sh is None:
        pytest.skip("no sh")
    path = tmp_path / "june-cloud"
    path.write_text(script)
    result = subprocess.run([sh, "-n", str(path)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_no_key_and_no_real_address(text, files):
    assert not KEY_BLOCKS.search(text)
    assert not KEY.search(text), "this looks like a WireGuard key"
    assert not KEY_LINE.search(text), "this looks like an SSH key"
    assert not EMAIL.search(text)
    for found in ADDRESS.findall(text):
        assert found == "127.0.0.1", f"an address that is not this machine: {found}"
    settings = files["/etc/june-cloud/settings"]["content"]
    values = dict(line.split("=", 1) for line in settings.splitlines() if line and not line.startswith("#"))
    for name in ("JUNE_TAG", "TUNNEL_SERVER", "TUNNEL_PHONE", "TUNNEL_ADMIN", "PHONE_PUBLIC_KEY", "ADMIN_PUBLIC_KEY"):
        assert values[name] == "REPLACE_ME", f"{name} must be left for the owner to fill in"
    assert values["JUNE_REPO"].startswith("https://github.com/")
    assert files["/etc/june-cloud/settings"]["permissions"] == "0600"


def test_the_machine_makes_its_own_tunnel_key(script):
    assert "wg genkey" in script
    assert re.search(r"echo \"PrivateKey = \$\(cat /etc/wireguard/server\.key\)\"", script)
    # the private key is never printed to the console or the log
    for line in script.splitlines():
        if "say " in line or "/dev/console" in line:
            assert "server.key" not in line, line
    assert "umask 077" in script


@pytest.mark.parametrize("doc", DOCS, ids=lambda path: path.name)
def test_the_docs_are_there_and_their_links_work(doc):
    assert doc.is_file()
    text = doc.read_text()
    for target in re.findall(r"\]\((?!https?://|#|mailto:)([^)\s#]+)", text):
        assert (doc.parent / target).exists(), f"{doc.name} links to {target}, which is not there"


def test_root_never_runs_or_writes_inside_the_june_account(script):
    # `playwright install-deps` from June's tool folder would be root running code June can change,
    # and a root write into June's folder follows any link June planted there.
    assert "install-deps" not in script and "tooldir" not in script
    for line in script.splitlines():
        if "JUNE_ACCOUNT" in line:
            assert "runuser" in line or line.strip().startswith("JUNE_ACCOUNT="), line
        assert "$JUNE_ACCOUNT/" not in line, line
    assert not re.search(r"install\s+(-d\s+)?-o june", script)
    assert "chown" not in script


def test_setup_order(script):
    setup = script[script.index("        setup)\n") if "        setup)\n" in script else script.index("  setup)\n") :]
    steps = [line.strip() for line in setup.split("release)")[0].splitlines() if line.strip() and not line.strip().startswith("#")]
    wanted = [
        "firewall",
        "apt-get install -y --no-install-recommends wireguard git curl ca-certificates openssl",
        "tunnel",
        "reload_ssh",
        "apt-get install -y --no-install-recommends nginx",
        "front",
        'release "$JUNE_TAG"',
    ]
    positions = [steps.index(step) for step in wanted]
    assert positions == sorted(positions), "nginx waits for the tunnel, so the tunnel comes first"
    assert not any("nginx" in step for step in steps[: positions[3] + 1])


def test_ssh_reload_works_with_socket_activation(script):
    reload = script[script.index("reload_ssh() {") :].split("}")[0]
    assert "sshd -t" in reload
    assert "try-reload-or-restart" in reload and "systemctl reload" not in reload
    assert reload.rstrip().endswith("|| true")


def test_the_personality_file_is_seeded_and_kept(script):
    assert '[ -e "$HOME/.june/SOUL.md" ] || cp "$1" "$HOME/.june/SOUL.md"' in script
    assert '"$work/june/SOUL.md"' in script


def test_the_config_is_made_by_the_june_account_and_never_replaced(files, script):
    toml = files["/etc/june-cloud/june.toml.in"]["content"]
    assert 'host = "127.0.0.1"' in toml and "0.0.0.0" not in toml
    assert 'provider = "claude"' in toml and "docs = false" in toml
    configure = script[script.index("configure() {") :].split("\n      }")[0]
    assert "runuser -u june" in configure
    assert '[ -e "$HOME/.june/config/june.local.toml" ] ||' in configure
