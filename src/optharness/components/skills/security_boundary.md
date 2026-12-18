# Security boundary checks

- Normalize untrusted input before validating it. Resolve paths and ensure the final target stays within the intended workspace root.
- Reject traversal, absolute-path escape, and symlink escape while preserving valid in-root inputs.
- Reject carriage returns and line feeds in headers and URLs when those values cross protocol boundaries.
- Strip credentials and sensitive query data before retaining or comparing cross-domain evidence.
- Test ordinary accepted inputs alongside boundary and escape cases.
