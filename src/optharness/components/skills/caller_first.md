# Caller-first compatibility checks

- Before changing a public interface, search for its callers, examples, adapters, and existing tests.
- Record the return shape and edge cases the callers rely on, including tuple versus object, `None` versus an empty value, ordering, aliases, and error behavior when applicable.
- Base compatibility decisions on repository evidence. Add checks for the callers affected by the change.
