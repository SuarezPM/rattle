// Copyright 2026 Rattle Foundation contributors
// SPDX-License-Identifier: Apache-2.0

// As in x509, the check of the text is that of crypto.
#[cfg(panic = "unwind")]
#[path = "../../../crypto/src/proved.rs"]
mod check;

#[cfg(panic = "unwind")]
#[test]
fn text_is_that_of_frame_rt() {
    let rust = include_str!("../frame.rs").replace("\r\n", "\n");
    let rt = include_str!("../../frame/src/frame.rt").replace("\r\n", "\n");
    check::same_text(&rust, &rt, "frame/src/frame.rt");
}
