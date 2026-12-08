"""The live shopping backend: real search results, real product pages, Crossmint for checkout.

Only the console (and a person running the smoke-test commands) uses this package. Evals and
unit tests never reach the network: tests hand in fake fetchers and saved responses.
"""
