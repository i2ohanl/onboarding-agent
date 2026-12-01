"""The store contract against the in-memory fake (offline). The same tests run against
MongoDB in test_integration_onboarding_store.py."""

import pytest
from onboarding_helpers import InMemoryPlanStore
from onboarding_store_contract import StoreContract


class TestInMemoryPlanStore(StoreContract):
    @pytest.fixture
    def store(self):
        return InMemoryPlanStore()
