from cosmotech_api.models.organization_access_control import OrganizationAccessControl
from cosmotech_api.models.solution_access_control import SolutionAccessControl
from cosmotech_api.models.workspace_access_control import WorkspaceAccessControl

from Babylon.commands.macro.helpers.common import diff
from Babylon.commands.macro.helpers.resources import default_deleters, default_deployers
from Babylon.commands.macro.helpers.workspace.superset_helper import _patch_metadata
from Babylon.core import ALLOWED_RESOURCES
from Babylon.core.destroy import DESTROY_ORDER


def test_organization_diff():
    acl1 = [
        OrganizationAccessControl(id="toto@cosmotech.com", role="reader"),
        OrganizationAccessControl(id="tata@cosmotech.com", role="writer"),
    ]
    acl2 = [
        OrganizationAccessControl(id="toto@cosmotech.com", role="admin"),  # updated
        OrganizationAccessControl(id="titi@cosmotech.com", role="reader"),  # added
    ]
    to_add, to_delete, to_update = diff(acl1, acl2)
    assert to_add[0] == "titi@cosmotech.com"
    assert to_delete[0] == "tata@cosmotech.com"
    assert to_update[0] == "toto@cosmotech.com"


def test_workspace_diff():
    acl1 = [
        WorkspaceAccessControl(id="toto@cosmotech.com", role="reader"),
        WorkspaceAccessControl(id="tata@cosmotech.com", role="writer"),
    ]
    acl2 = [
        WorkspaceAccessControl(id="toto@cosmotech.com", role="admin"),  # updated
        WorkspaceAccessControl(id="titi@cosmotech.com", role="reader"),  # added
    ]
    to_add, to_delete, to_update = diff(acl1, acl2)
    assert to_add[0] == "titi@cosmotech.com"
    assert to_delete[0] == "tata@cosmotech.com"
    assert to_update[0] == "toto@cosmotech.com"


def test_solution_diff():
    acl1 = [
        SolutionAccessControl(id="toto@cosmotech.com", role="reader"),
        SolutionAccessControl(id="tata@cosmotech.com", role="writer"),
    ]
    acl2 = [
        SolutionAccessControl(id="toto@cosmotech.com", role="admin"),  # updated
        SolutionAccessControl(id="titi@cosmotech.com", role="reader"),  # added
    ]
    to_add, to_delete, to_update = diff(acl1, acl2)
    assert to_add[0] == "titi@cosmotech.com"
    assert to_delete[0] == "tata@cosmotech.com"
    assert to_update[0] == "toto@cosmotech.com"


def test_patch_metadata(tmp_path):
    meta_file = tmp_path / "metadata.yaml"
    meta_file.write_text("type: something", encoding="utf-8")
    _patch_metadata(tmp_path)
    patched_content = meta_file.read_text(encoding="utf-8")
    assert patched_content == "type: assets"


def test_real_deployers_and_deleters_cover_every_resource():
    assert set(default_deployers()) == set(ALLOWED_RESOURCES)
    assert set(default_deleters()) == set(DESTROY_ORDER)
