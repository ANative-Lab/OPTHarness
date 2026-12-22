"""External execution contract; shared evaluation remains owned by OPTHarness."""
from abc import ABC, abstractmethod
from optharness.agents import AgentRuntime


class ExternalHarnessAgent(AgentRuntime, ABC):
    version = 'v1'

    @staticmethod
    def normalize_options(options):
        return dict(options)

    @staticmethod
    def validate_settings(settings):
        pass

    def __init__(self, model, snapshot, *, settings):
        super().__init__(model, snapshot)
        self.settings = settings

    @abstractmethod
    def answer(self, sample):
        """Return (answer, prediction row) without calling HarnessEngine."""
        raise NotImplementedError
