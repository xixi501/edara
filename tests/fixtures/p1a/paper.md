# A Fixture Paper for the P1a Slice

## Abstract

We introduce a hierarchical semantic field for 3D language grounding. The method combines Gaussian primitives with SAM-derived masks. This is a synthetic fixture, not a real scientific claim.

## Method

Our method builds a hierarchical SAM tree and assigns language features to 3D Gaussians. Each Gaussian carries a language embedding produced by the hierarchy. The hierarchy is built from multi-view masks.

## Results

On the fixture benchmark, the method improves boundary mIoU by 12 points over the baseline. The improvement is limited to indoor scenes. A second synthetic result is reported for the fixture only.

## Limitations

The fixture report does not establish outdoor generalization. Memory and latency are not measured. These limitations are part of the synthetic fixture.
