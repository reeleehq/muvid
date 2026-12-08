"""A look may never load an option from a file (ffmpeg 7+: ``/name=path``)."""

import pytest

from muvid.footage.edl import _validate_look_no_file_options


@pytest.mark.parametrize(
    "look",
    [
        "hue=/s=/etc/passwd",  # the hole: hue's options are not on a list
        "eq=contrast=1.1:/brightness=/etc/hosts",  # a later option
        "hue='/s'=/etc/passwd",  # quoted
        "hue= /s=/etc/passwd",  # white space ffmpeg strips
        "hue=\\/s=/etc/passwd",  # escaped
        "scale=1920:1080,vignette=/angle=/dev/zero",  # in a later link
    ],
)
def test_an_option_loaded_from_a_file_is_refused_on_every_link(look):
    with pytest.raises(ValueError, match="from a file"):
        _validate_look_no_file_options(0, look)


@pytest.mark.parametrize(
    "look", ["hue=s=0", "eq=gamma=1/2:contrast=1.1", "vignette=PI/4", "lut3d=file=warm.cube"]
)
def test_ordinary_looks_pass(look):
    _validate_look_no_file_options(0, look)
