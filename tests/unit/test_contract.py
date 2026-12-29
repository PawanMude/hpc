import hashlib

from helpers import ROOT

# Pinned in both repositories. Changing the contract requires changing hpc-terminate too.
CONTRACT_SHA256 = "7d55db8126e0b837fff481dff8b9dd330f783b2b0bc05134a5d5c46b553f67ed"


def test_manifest_contract_is_unchanged():
    digest = hashlib.sha256((ROOT / "contracts/manifest-v1.md").read_bytes()).hexdigest()
    assert digest == CONTRACT_SHA256, "manifest contract changed: update hpc-terminate in the same change"
