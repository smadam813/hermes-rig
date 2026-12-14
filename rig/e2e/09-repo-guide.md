# Repository guide

## What this repository is

A small Node.js library with no dependencies. It exports greeting functions from `src/greet.js`.
Unit tests live in `test/` and run with Node's built-in test runner.

## Setup

None. The project has no dependencies.

## Checks you must run

- `npm test` passes when it exits 0 and its summary reports `fail 0`.

## Checks you must not try

- The integration tests (CI job `integration`). They need a Postgres container and this rig has no Docker daemon. Name them as left out in your stage's outputs.

## Conventions

- Every exported function has a unit test in `test/`.

## Pull requests

- One change per pull request.
