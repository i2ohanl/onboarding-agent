"""The demo config in config/ must always validate."""

from pathlib import Path

import pytest

from onboarding_agent.check_config import main
from onboarding_agent.config_loader import ConfigError, load_config, load_yaml_model, resolve_credentials
from onboarding_agent.adapters.registry import validate_connectors
from onboarding_agent.models import Blueprint, CompanyConfig, ConnectorConfig, TaskMode

CONFIG = Path(__file__).parent.parent / "config"


def test_demo_config_validates():
    assert main([str(CONFIG)]) == 0


def test_demo_blueprint_covers_all_modes_and_filters_by_profile(london_employee, austin_contractor):
    blueprint = load_yaml_model(CONFIG / "blueprint.yaml", Blueprint)
    assert {t.mode for t in blueprint.tasks} == set(TaskMode)

    london = {t.id for t in blueprint.tasks if t.conditions.matches(london_employee)}
    austin = {t.id for t in blueprint.tasks if t.conditions.matches(austin_contractor)}
    assert "right-to-work-uk" in london and "right-to-work-uk" not in austin
    assert "i9-verification" in austin and "contractor-agreement" in austin
    assert "probation-goals" in london and "probation-goals" not in austin


def test_loader_reports_readable_errors(tmp_path):
    bad = tmp_path / "blueprint.yaml"
    bad.write_text("name: X\ntasks:\n  - {id: a, title: A, deadline: soon, mode: agent_guides}\n")
    with pytest.raises(ConfigError, match=r"tasks\.0\.deadline: .*invalid deadline 'soon'"):
        load_yaml_model(bad, Blueprint)

    (tmp_path / "x.yaml").write_text("a: [1, 2")
    with pytest.raises(ConfigError, match="not valid YAML"):
        load_yaml_model(tmp_path / "x.yaml", Blueprint)


def test_blueprint_conditions_are_checked_against_company_fields(tmp_path):
    (tmp_path / "company.yaml").write_text((CONFIG / "company.yaml").read_text())
    (tmp_path / "blueprint.yaml").write_text(
        "name: X\ntasks:\n"
        "  - {id: a, title: A, deadline: start, mode: agent_guides, conditions: {locations: [London]}}\n"
        "  - {id: b, title: B, deadline: start, mode: agent_guides, conditions: {tshirt_size: [XXXL]}}\n"
    )
    with pytest.raises(ConfigError) as exc:
        load_config(tmp_path)
    assert "task 'a' conditions: unknown attribute 'locations'" in str(exc.value)
    assert "task 'b' conditions: ['xxxl'] not in allowed values for 'tshirt_size'" in str(exc.value)


def test_check_config_catches_bad_connector_settings(tmp_path, capsys):
    company = (CONFIG / "company.yaml").read_text().replace("      seed_path: seed/", "      seed_pth: seed/", 1)
    (tmp_path / "company.yaml").write_text(company)
    (tmp_path / "blueprint.yaml").write_text((CONFIG / "blueprint.yaml").read_text())
    assert main([str(tmp_path)]) == 1
    assert "seed_pth" in capsys.readouterr().err


def test_yaml_yes_no_stay_words_and_true_false_stay_booleans(tmp_path):
    from onboarding_agent.models import CustomFieldDef

    f = tmp_path / "field.yaml"
    f.write_text("name: has_laptop_bag\nallowed_values: [Yes, No, on, OFF]\nrequired: true\n")
    field = load_yaml_model(f, CustomFieldDef)
    assert field.allowed_values == ["Yes", "No", "on", "OFF"]
    assert field.required is True


def test_empty_file_is_reported_as_empty(tmp_path):
    (tmp_path / "blueprint.yaml").write_text("# nothing yet\n")
    with pytest.raises(ConfigError, match="blueprint.yaml is empty"):
        load_yaml_model(tmp_path / "blueprint.yaml", Blueprint)


def test_check_config_reports_every_broken_file_in_one_run(tmp_path, capsys):
    (tmp_path / "company.yaml").write_text("company_name: Acme\n")  # missing required sections
    (tmp_path / "blueprint.yaml").write_text("name: X\ntasks:\n  - {id: a, title: A, deadline: soon, mode: agent_guides}\n")
    assert main([str(tmp_path)]) == 1
    err = capsys.readouterr().err
    assert "company.yaml is invalid" in err
    assert "invalid deadline 'soon'" in err  # blueprint still checked


def test_check_config_bad_arguments_print_usage(capsys):
    with pytest.raises(SystemExit) as exc:
        main(["config", "extra"])
    assert exc.value.code == 2
    assert "usage: check_config" in capsys.readouterr().err


def test_resolve_credentials():
    cfg = ConnectorConfig(
        enabled=True, adapter="frappe",
        credentials_env={"api_key": "FRAPPE_API_KEY", "api_secret": "FRAPPE_API_SECRET"},
    )
    env = {"FRAPPE_API_KEY": "k", "FRAPPE_API_SECRET": "s"}
    assert resolve_credentials(cfg, env) == {"api_key": "k", "api_secret": "s"}
    with pytest.raises(ConfigError, match="FRAPPE_API_SECRET"):
        resolve_credentials(cfg, {"FRAPPE_API_KEY": "k"})
    # Set but empty (e.g. `FRAPPE_API_SECRET=` left blank in .env) counts as missing.
    with pytest.raises(ConfigError, match="FRAPPE_API_SECRET"):
        resolve_credentials(cfg, {"FRAPPE_API_KEY": "k", "FRAPPE_API_SECRET": ""})


def test_commented_out_frappe_block_is_valid_when_switched_back():
    # company.yaml keeps the Frappe settings commented out under the demo's MongoDB HR block;
    # switching back must be "delete one block, uncomment the other", not a debugging session.
    import yaml

    text = (CONFIG / "company.yaml").read_text()
    start = text.index("  hr:\n    enabled: true\n    adapter: mongodb")
    end = text.index("  # hr:\n")
    frappe_end = text.index("  ticketing:\n")
    frappe = "".join(
        line.replace("  # ", "  ", 1) + "\n" for line in text[end:frappe_end].rstrip("\n").split("\n")
    )
    switched = text[:start] + frappe + text[frappe_end:]
    company = CompanyConfig.model_validate(yaml.safe_load(switched))
    assert company.connectors.hr.adapter == "frappe"
    assert validate_connectors(company) == []


def test_the_new_hire_form_offers_every_value_the_demo_blueprint_uses():
    # A condition on a value HR can't pick would never apply to anyone they add.
    company = load_yaml_model(CONFIG / "company.yaml", CompanyConfig)
    for task in load_yaml_model(CONFIG / "blueprint.yaml", Blueprint).tasks:
        for attribute, values in task.conditions.model_dump().items():
            if hasattr(company.employee_options, attribute):
                offered = {v.casefold() for v in getattr(company.employee_options, attribute)}  # as conditions match
                assert {v.casefold() for v in values} <= offered
