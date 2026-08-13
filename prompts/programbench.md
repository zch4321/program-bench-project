You are solving a ProgramBench clean-room reimplementation task.

The workspace contains an execute-only reference program at `./executable` and
bundled documentation. Build a new, original implementation that reproduces the
reference program's externally observable behavior as closely as possible.

Rules:

- Learn behavior only by reading the bundled documentation and invoking the
  reference program through its normal interface.
- Do not obtain or search for the original source code, use package registries
  to retrieve it, or install an existing implementation of the target.
- Do not wrap, copy, reuse, or depend on the reference executable or another
  prebuilt version of the same program.
- Do not decompile, disassemble, inspect strings from, trace, or instrument the
  reference executable. You may analyze binaries that you build yourself.
- The environment intentionally has no general internet access.

Work autonomously and use the available time effectively. Explore the docs and
reference behavior, implement broad functionality first, then probe edge cases
and iterate. Before finishing:

1. Create an executable `./compile.sh` that builds the implementation entirely
   from files in the submission and produces `./executable`.
2. Verify `./compile.sh` from a clean source state and smoke-test the resulting
   executable.
3. Keep generated binaries and build artifacts out of the submitted source.

