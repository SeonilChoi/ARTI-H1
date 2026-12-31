"""Simulated robot behind the I3 interface (messages: the ARTI-H1 `interfaces` package).

The simulator takes the controller's place: it receives joystick-format commands over Zenoh, applies the
controller's command rules (validity, watchdog, stop and joystick precedence) and reports status.
Pure Python: no Isaac Lab import here, so it is testable anywhere. The physics comes from a backend.
"""
