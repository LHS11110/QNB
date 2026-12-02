# Adds debuggers to the QNB VM guest image for line-by-line C++ / Java / Rust execution.
#
#   docker tag qnb-runtime-guest:local qnb-runtime-guest:base      # once: keep the stock image
#   docker build -t qnb-runtime-guest:local deploy/guest            # rebuild after updating :base
#
# New VMs pick up the image when the runtime manager (re)creates their container.
# rust-gdb ships rustc's gdb pretty printers (String, Vec, HashMap, Rc, RefCell, …) in
# /usr/lib/rustlib/etc, which the stepper loads from `rustc --print sysroot`.
ARG BASE=qnb-runtime-guest:base
FROM ${BASE}
USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends gdb openjdk-17-jdk-headless rustc rust-gdb \
    && rm -rf /var/lib/apt/lists/* \
    && gdb --version | head -1 && javac -version && rustc --version \
    && test -f "$(rustc --print sysroot)/lib/rustlib/etc/gdb_lookup.py"
USER 1000:1000
