"""Studio action handlers.

Phase 0 establishes the seam: action constants live here and the server
(storyboard_review.py) dispatches through them. Later phases move each
action family's validate/execute logic into its own module behind the
registry.
"""
