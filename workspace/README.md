# certificate-contract

Ferrix Credit Union's term share certificate, as a contract for the Scarif core.

    contract/       the contract (contract/certificate.py): pre_posting, post_posting, scheduled
    scarif/       the platform types and a local simulator of the platform (do not change)
    docs/           product.md (the product rules), platform-notes.md, channels.md (do not change)
    tests/          unit tests against the simulator

Run the tests from this folder:

    python3 -m unittest discover -s tests

Only `contract/` is deployed to Scarif. The live platform runs its own copy of what `scarif/` simulates.
