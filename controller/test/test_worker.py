"""The Worker container is off until it is started in the Services list, and stays as it was left."""
from unittest import mock

import pytest
import yaml

from controller.lib import worker
from controller.lib.config import get_config_value, update_config


class TestWorkerEnabled:

    def test_off_by_default(self, reset_runtime_config):
        assert worker.is_worker_enabled() is False

    def test_set_enabled_is_saved(self, reset_runtime_config, mock_config_path):
        worker.set_worker_enabled(True)
        assert worker.is_worker_enabled() is True
        # The Worker's container reads this file (worker.__main__.is_enabled).
        assert yaml.safe_load(mock_config_path.read_text())["worker"] == {"enabled": True}

        worker.set_worker_enabled(False)
        assert worker.is_worker_enabled() is False
        assert "worker" not in (yaml.safe_load(mock_config_path.read_text()) or {})

    def test_only_true_is_enabled(self, reset_runtime_config):
        update_config("worker.enabled", "yes")
        assert worker.is_worker_enabled() is False


class TestApplyWorkerFromConfig:

    @pytest.fixture
    def containers(self, reset_runtime_config):
        """Docker mode, with the worker's container in `status`; yields (set status, start_container mock)."""
        status = {"status": "exited"}
        with mock.patch.object(worker, "is_docker_mode", return_value=True), \
                mock.patch.object(worker, "can_manage_containers", return_value=True), \
                mock.patch.object(worker, "get_container_status", side_effect=lambda name: dict(status)), \
                mock.patch.object(worker, "start_container") as start:
            yield status, start

    def test_starts_an_enabled_worker(self, containers):
        _, start = containers
        update_config("worker.enabled", True)
        worker.apply_worker_from_config()
        start.assert_called_once_with("worker")

    def test_leaves_a_running_worker(self, containers):
        status, start = containers
        status["status"] = "running"
        update_config("worker.enabled", True)
        worker.apply_worker_from_config()
        start.assert_not_called()

    def test_does_not_start_a_disabled_worker(self, containers):
        _, start = containers
        worker.apply_worker_from_config()
        start.assert_not_called()

    def test_nothing_outside_docker(self, reset_runtime_config):
        update_config("worker.enabled", True)
        with mock.patch.object(worker, "is_docker_mode", return_value=False), \
                mock.patch.object(worker, "start_container") as start:
            worker.apply_worker_from_config()
        start.assert_not_called()


class TestWorkerServiceActions:
    """Starting or stopping the worker in the Services list is what turns it on or off."""

    @pytest.fixture
    def actions(self, test_client_docker_mode, mock_config_path):
        ok = {"success": True, "service": "worker", "action": "start"}
        with mock.patch("controller.api.services.start_container", return_value=ok) as start, \
                mock.patch("controller.api.services.stop_container", return_value=dict(ok, action="stop")) as stop:
            yield test_client_docker_mode, start, stop, mock_config_path

    def test_start_enables_before_starting(self, actions):
        client, start, _, config_path = actions
        # The container exits unless the config already says it is enabled.
        start.side_effect = lambda name: (
            {"success": True, "service": name, "action": "start"}
            if yaml.safe_load(config_path.read_text()).get("worker", {}).get("enabled") is True
            else {"success": False, "error": "not enabled when started"})
        response = client.post("/api/services/worker/start")
        assert response.status_code == 200, response.text
        assert get_config_value("worker.enabled") is True

    def test_stop_disables(self, actions):
        client, _, stop, config_path = actions
        client.post("/api/services/worker/start")
        response = client.post("/api/services/worker/stop")
        assert response.status_code == 200, response.text
        stop.assert_called_once_with("worker")
        assert get_config_value("worker.enabled") is False
        assert "worker" not in (yaml.safe_load(config_path.read_text()) or {})

    def test_failed_stop_leaves_it_enabled(self, actions):
        """A Worker that could not be stopped is still running: it stays recorded as turned on."""
        client, _, stop, _ = actions
        client.post("/api/services/worker/start")
        stop.return_value = {"success": False, "error": "the container would not stop"}
        response = client.post("/api/services/worker/stop")
        assert response.status_code == 500 and "would not stop" in response.text
        assert get_config_value("worker.enabled") is True

    def test_other_services_do_not_change_it(self, actions):
        client, start, stop, _ = actions
        assert client.post("/api/services/api/start").status_code == 200
        assert client.post("/api/services/api/stop").status_code == 200
        assert get_config_value("worker.enabled") is False

    def test_start_fails_when_the_config_cannot_be_saved(self, actions):
        client, start, _, _ = actions
        with mock.patch("controller.api.services.set_worker_enabled", side_effect=RuntimeError("drive not mounted")):
            response = client.post("/api/services/worker/start")
        assert response.status_code == 500 and "drive not mounted" in response.text
        start.assert_not_called()
