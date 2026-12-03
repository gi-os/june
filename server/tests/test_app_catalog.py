"""The catalog (app_packages/catalog.py): its index, its signature, its serial, installing from it and its updates."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from app_rig import make_rig, play
from june_server.app_packages import kit
from june_server.app_packages.catalog import CHECKOUT, Catalog, parse_index
from june_server.app_packages.manifest import read
from june_server.errors import ApiError

needs_ssh_keygen = pytest.mark.skipif(shutil.which("ssh-keygen") is None, reason="needs ssh-keygen")


def test_every_catalog_entry_matches_its_folder_and_runs_on_its_samples():
    index = parse_index((CHECKOUT / "index.toml").read_text())
    assert {entry.id for entry in index.entries} == {"june.countdown", "june.spending-watch"}
    for entry in index.entries:
        package = read(CHECKOUT / entry.path, trusted=True, catalog=True)
        assert package.digest == entry.digest, f"{entry.id}: run june app check {entry.path} --catalog and put its digest in index.toml"
        said: list[str] = []
        assert kit.check(CHECKOUT / entry.path, catalog=True, here=True, say=said.append) == 0, "\n".join(said)


class Signer:
    """A release key made for the test, and the allowed-signers file that trusts it."""

    def __init__(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        self.key = folder / "release"
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "release", "-f", str(self.key)], check=True)
        self.signers = folder / "allowed_signers"
        self.signers.write_text(f'release namespaces="git,june-catalog" {(folder / "release.pub").read_text().strip()}\n')  # as deploy.md says

    def sign(self, catalog: Path) -> None:
        (catalog / "index.toml.sig").unlink(missing_ok=True)
        subprocess.run(["ssh-keygen", "-q", "-Y", "sign", "-f", str(self.key), "-n", "june-catalog", str(catalog / "index.toml")], check=True)


def signed_copy(tmp_path: Path) -> tuple[Path, Signer]:
    catalog = tmp_path / "catalog"
    shutil.copytree(CHECKOUT, catalog)
    signer = Signer(tmp_path / "keys")
    signer.sign(catalog)
    return catalog, signer


@needs_ssh_keygen
def test_the_catalog_counts_only_when_signed_and_never_goes_back(tmp_path):
    catalog, signer = signed_copy(tmp_path)
    serial = tmp_path / "data" / "serial"
    reader = Catalog(catalog, serial, signers=signer.signers)
    assert reader.load().problem == "" and len(reader.load().entries) == 2
    shipped = parse_index((catalog / "index.toml").read_text()).serial
    assert serial.read_text().strip() == str(shipped)

    index = catalog / "index.toml"
    index.write_text(index.read_text().replace('reviewed = "2026-12-03"', 'reviewed = "2026-12-04"', 1))
    assert reader.load().problem == "The catalog's signature doesn't match index.toml"
    other = Signer(tmp_path / "other")
    other.sign(catalog)
    assert reader.load().problem == "The catalog's signature isn't from an allowed signer for june-catalog"
    (catalog / "index.toml.sig").unlink()
    assert reader.load().problem == "The catalog isn't signed"

    serial.write_text(f"{shipped + 4}\n")  # a newer catalog was seen once: this one is older, so it is an old one played again
    signer.sign(catalog)
    assert reader.load().problem == f"This catalog (serial {shipped}) is older than one already seen ({shipped + 4})"
    assert reader.load().entries == []


@needs_ssh_keygen
def test_installing_from_the_catalog_and_its_updates(tmp_path):
    catalog, signer = signed_copy(tmp_path)
    rig = make_rig(tmp_path / "rig")
    rig.packages.catalog = Catalog(catalog, tmp_path / "serial", signers=signer.signers)

    async def scenario():
        entries = rig.packages.catalog_entries()
        proposal = await rig.packages.install_from_catalog("june.countdown")
        said = await rig.approve(proposal.id)
        record = rig.packages.store.by_package("june.countdown")
        again = None
        try:
            await rig.packages.install_from_catalog("june.countdown")
        except ApiError as error:
            again = error
        # A new version that reaches no further, in a newer signed index: it goes in by itself.
        app = catalog / "apps" / "june.countdown"
        text = (catalog / "index.toml").read_text()
        index = parse_index(text)
        shipped = index.find("june.countdown")
        newer = shipped.version.rsplit(".", 1)[0] + "." + str(int(shipped.version.rsplit(".", 1)[1]) + 1)
        (app / "app.toml").write_text((app / "app.toml").read_text().replace(f'version = "{shipped.version}"', f'version = "{newer}"'))
        (app / "view.py").write_text((app / "view.py").read_text().replace('"Countdown"}', f'"Countdown"}}  # {newer}'))
        digest = read(app, trusted=True, catalog=True).digest
        text = text.replace(f"serial = {index.serial}", f"serial = {index.serial + 1}").replace(
            f'version = "{shipped.version}"\ndigest = "{shipped.digest}"', f'version = "{newer}"\ndigest = "{digest}"')
        (catalog / "index.toml").write_text(text)
        signer.sign(catalog)
        synced = await rig.packages.sync_catalog()
        version = rig.packages.store.get(record.install_id).version
        # The catalog withdraws it: the installed copy is paused.
        (catalog / "index.toml").write_text(text.replace(f"serial = {index.serial + 1}", f"serial = {index.serial + 2}")
                                            + f'\n[[withdrawn]]\nid = "june.countdown"\nversions = ["{newer}"]\nwhy = "Showed the wrong dates"\n')
        signer.sign(catalog)
        await rig.packages.sync_catalog()
        return entries, proposal, said, record, again, synced, (version, newer)

    entries, proposal, said, record, again, synced, version = play(scenario)
    shown = {entry["package_id"]: entry for entry in entries}
    assert set(shown) == {"june.countdown", "june.spending-watch"}
    assert shown["june.spending-watch"]["reads"] == [{"kind": "money", "why": "To add up this month's spending by category"}]
    assert shown["june.countdown"]["reviewed"] == "2026-12-03" and "installed" not in shown["june.countdown"]
    assert "From the catalog, reviewed 2026-12-03" in rig.proposals.content(proposal.id)
    assert said == "done: Installed Countdown."
    assert record.origin == "catalog" and record.reviewed == "2026-12-03"
    assert again is not None and again.status == 409
    assert synced == ["updated Countdown"] and version[0] == version[1]
    after = rig.packages.store.get(record.install_id)
    assert after.paused and after.paused_by == "june" and "Showed the wrong dates" in after.paused_why
    with pytest.raises(ApiError) as caught:
        play(lambda: rig.packages.install_from_catalog("june.nothing"))
    assert caught.value.status == 404


def test_an_unsigned_catalog_lists_nothing(tmp_path):
    rig = make_rig(tmp_path)
    rig.packages.catalog = Catalog(CHECKOUT, tmp_path / "serial", signers=tmp_path / "none")
    assert rig.packages.catalog_entries() == []
    assert rig.packages.catalog_index().problem in ("The catalog isn't signed", "ssh-keygen isn't installed, so the catalog's signature can't be checked")



@needs_ssh_keygen
def test_a_release_key_allowed_only_for_tags_doesnt_sign_the_catalog(tmp_path):
    catalog, signer = signed_copy(tmp_path)
    tags_only = tmp_path / "tags_only"
    tags_only.write_text(signer.signers.read_text().replace('namespaces="git,june-catalog"', 'namespaces="git"'))
    assert Catalog(catalog, tmp_path / "serial", signers=tags_only).load().problem.startswith("The release key isn't allowed to sign the catalog")


@needs_ssh_keygen
def test_a_broken_catalog_update_doesnt_stop_the_others(tmp_path):
    catalog, signer = signed_copy(tmp_path)
    rig = make_rig(tmp_path / "rig")
    rig.packages.catalog = Catalog(catalog, tmp_path / "serial", signers=signer.signers)

    async def scenario():
        for package_id in ("june.spending-watch", "june.countdown"):  # the newest first in the pass: Countdown, which fails
            proposal = await rig.packages.install_from_catalog(package_id)
            assert (await rig.approve(proposal.id)).startswith("done")
        countdown = rig.packages.store.by_package("june.countdown")
        countdown.updated_at = "2099-01-01T00:00:00+00:00"  # so the pass meets it first
        rig.packages.store.save(countdown)
        assert [record.package_id for record in rig.packages.store.all()][0] == "june.countdown"
        app = catalog / "apps" / "june.countdown"
        text = (catalog / "index.toml").read_text()
        index = parse_index(text)
        shipped, watch_version = index.find("june.countdown"), index.find("june.spending-watch").version
        newer = shipped.version.rsplit(".", 1)[0] + "." + str(int(shipped.version.rsplit(".", 1)[1]) + 1)
        (app / "app.toml").write_text((app / "app.toml").read_text().replace(f'version = "{shipped.version}"', f'version = "{newer}"'))
        text = text.replace(f"serial = {index.serial}", f"serial = {index.serial + 1}").replace(
            f'version = "{shipped.version}"\ndigest = "{shipped.digest}"', f'version = "{newer}"\ndigest = "{read(app, trusted=True, catalog=True).digest}"')
        text += f'\n[[withdrawn]]\nid = "june.spending-watch"\nversions = ["{watch_version}"]\nwhy = "Added up refunds wrong"\n'
        (catalog / "index.toml").write_text(text)
        signer.sign(catalog)

        async def broken(*args, **kwargs):
            raise RuntimeError("its tools didn't start")

        rig.packages._apply_update = broken  # the first app's update fails after its rollback
        return await rig.packages.sync_catalog()

    said = play(scenario)
    assert "couldn't update Countdown" in said
    watch = rig.packages.store.by_package("june.spending-watch")
    assert watch.paused and "Added up refunds wrong" in watch.paused_why


@needs_ssh_keygen
def test_a_rolled_back_update_isnt_put_in_again_until_a_newer_one_comes(tmp_path):
    catalog, signer = signed_copy(tmp_path)
    rig = make_rig(tmp_path / "rig")
    rig.packages.catalog = Catalog(catalog, tmp_path / "serial", signers=signer.signers)
    app = catalog / "apps" / "june.countdown"

    def release(text: str, version_from: str, version_to: str, serial: int) -> str:
        (app / "app.toml").write_text((app / "app.toml").read_text().replace(f'version = "{version_from}"', f'version = "{version_to}"'))
        (app / "view.py").write_text((app / "view.py").read_text() + f"# {version_to}\n")
        was = parse_index(text)
        entry = was.find("june.countdown")
        text = text.replace(f"serial = {was.serial}", f"serial = {serial}").replace(
            f'version = "{entry.version}"\ndigest = "{entry.digest}"', f'version = "{version_to}"\ndigest = "{read(app, trusted=True, catalog=True).digest}"')
        (catalog / "index.toml").write_text(text)
        signer.sign(catalog)
        return text

    async def scenario():
        proposal = await rig.packages.install_from_catalog("june.countdown")
        assert (await rig.approve(proposal.id)).startswith("done")
        record = rig.packages.store.by_package("june.countdown")
        shipped = record.version
        text = release((catalog / "index.toml").read_text(), shipped, "9.0.0", parse_index((catalog / "index.toml").read_text()).serial + 1)
        assert await rig.packages.sync_catalog() == ["updated Countdown"]
        text = release(text, "9.0.0", "9.1.0", parse_index(text).serial + 1)
        assert await rig.packages.sync_catalog() == ["updated Countdown"]
        await rig.packages.take_back_update(record.install_id, "9.1.0")  # the owner's Roll back in What June Did
        first = (await rig.packages.sync_catalog(), rig.packages.store.get(record.install_id).version)
        await rig.packages.take_back_update(record.install_id, "9.0.0")  # and again: back to what shipped
        second = (await rig.packages.sync_catalog(), rig.packages.store.get(record.install_id).version)
        release(text, "9.1.0", "9.2.0", parse_index(text).serial + 1)
        newer = await rig.packages.sync_catalog()
        return shipped, first, second, newer, rig.packages.store.get(record.install_id).version

    shipped, first, second, newer, now = play(scenario)
    assert first == ([], "9.0.0")  # the same catalog again: the version rolled back from stays out
    assert second == ([], shipped)  # a second roll back doesn't let the first one's version back in
    assert newer == ["updated Countdown"] and now == "9.2.0"  # a release above both goes in by itself
