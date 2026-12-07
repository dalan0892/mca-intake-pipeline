"""The intake rules as plain functions over a session: no HTTP, no commit.

Each function takes the session first, raises only project exceptions (`mca_intake.errors`)
and leaves committing to its caller.
"""
