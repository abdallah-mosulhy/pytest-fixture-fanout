"""An explicit demo suite. Run this file with load and loadfile to compare."""

from time import sleep

import pytest


@pytest.fixture(scope="module")
def catalog():
    sleep(0.05)
    return {index: index**2 for index in range(16)}


@pytest.mark.parametrize("index", range(16))
def test_lookup(catalog, index):
    assert catalog[index] == index * index
