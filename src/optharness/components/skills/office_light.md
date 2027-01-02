# Office delivery

Read the full request and identify every deliverable and acceptance condition. Aim for 4–8 shell calls on straightforward tasks. Use extra calls when validation exposes a problem.

1. Inspect related inputs together. Print compact schemas, counts and a few representative values. Keep full source data in files. Process every relevant row or page programmatically.
2. Write a reusable generation script in /tmp and run it. Avoid printing the script or whole tables back to the conversation. Preserve exact identifiers, formatting requirements, formulas and source provenance.
3. Reopen every output and compare it with the original inputs. Register an executable check with record_check. Assert completeness, representative values and requested layout. For text tasks verify the requested answer file. Repair issues and rerun the same check.
4. Report only the requested result and concise verification evidence.
