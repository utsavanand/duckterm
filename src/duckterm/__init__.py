"""Duckterm: local-first orchestrator for AI coding agents."""

__version__ = "0.4.244"

# The account service (duckterm.cloud) lives in a private repository; putting its
# src/ on sys.path adds it to this package without installing a second duckterm.
__path__ = __import__("pkgutil").extend_path(__path__, __name__)
