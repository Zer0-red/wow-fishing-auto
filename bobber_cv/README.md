# Upstream vision code

Adapted from `src/wowfish/vision` in
[rsamf/wow-fishing-forever at b1b88a35](https://github.com/rsamf/wow-fishing-forever/tree/b1b88a35c9d2446806e1c8e2bbce3db85844f1c2/src/wowfish/vision).
The upstream MIT licence is reproduced in `LICENSE`.

`matcher.py`, `calibrate.py`, and `region.py` retain the upstream algorithms;
their imports point to this local package. `template.py` loads the same pinned
gear assets from the paths supplied by this app instead of an upstream asset
package. The adapter in `bobber_vision.py` converts RGB captures to BGR, retains
two-frame cast confirmation and old-gear guards, and ensures tracking boxes
also fit small test frames.

The size sweep uses the upstream opaque-pixel mask, gold check, scale-peak
validation, and suggested threshold. Its conservative scale-peak check can
reject small, low-detail shapes which the old sampled matcher accepted.
