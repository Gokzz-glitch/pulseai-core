# Offline audit continuity

Stop the writer and use a byte-preserving copy of the log. Run with a trusted Python interpreter. Establish the first baseline only after independent approval of the starting history.

    python -I -B scripts/audit_checkpoint.py audit.log --initialize --out first.json

Store the receipt off-host with authenticated, append-only storage. Record its version against the correct deployment in an independently controlled register. Keep all earlier receipts. Retrieve the latest trusted version before each restart or recovery.

    python -I -B scripts/audit_checkpoint.py audit.log --previous first.json --out second.json

Omit --out for verification alone. A nonzero exit means stop and preserve the evidence. Never reinitialize to clear an error. The tool checks the previous exact byte prefix and the entire record chain. Line-ending conversion changes the prefix. Output includes a record count and digest only, and still requires private access.

This cannot detect missing records newer than the last trusted receipt, replacement of both the log and its trusted receipt, or inaccurate events at ingestion. It does not configure automatic startup enforcement, off-host retention or independent signing. GAP-09 remains open until those operational controls are reviewed and verified.
