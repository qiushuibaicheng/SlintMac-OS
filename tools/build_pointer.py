"""Build an optional LinuxFB-only Python binding from the pinned Slint sdist.

The stock wheel stays in the venv for other display backends. No system
libraries, installed packages, or input device permissions are modified.
"""
import argparse
import hashlib
from pathlib import Path
import shutil
import subprocess
import tarfile

ROOT = Path(__file__).resolve().parents[1]
SOURCE = "slint-1.19.1b1"
SHA256 = "2f0d30f33699d0a04834d2cb16502ac3c7d35ccbf48462b07952e3034afc27fa"
FEATURES = "backend-linuxkms-libinput,renderer-software,i-slint-common/fontconfig-dlopen"
GLUE = ("__init__.py", "_native.py", "language.py", "models.py", "loop.py")


def change(path, *edits):
    text = path.read_text("utf8")
    for old, new in edits:
        if text.count(old) != 1:
            raise ValueError(f"Unexpected Slint layout in {path.name}: {old[:38]}")
        text = text.replace(old, new)
    path.write_bytes(text.encode("utf8"))


def patch_linuxkms(kms):
    # The renderer already computes physical dirty rectangles, including both
    # ends of a cursor move. Carry them through the existing map callback.
    for file in ("fb_damage.rs", "pointer_batch.rs"):
        shutil.copyfile(ROOT / "native" / file, kms / file)
    change(kms / "lib.rs", ("mod fullscreenwindowadapter;", """mod fullscreenwindowadapter;
mod fb_damage;
mod pointer_batch;"""))
    change(kms / "display/swdisplay.rs", ("pub trait SoftwareBufferDisplay {",
        """pub trait SoftwareBufferDisplay {
    fn set_damage(&self, _area: i_slint_renderer_software::PhysicalRegion) {}"""))
    change(kms / "renderer/sw.rs",
           ("render(&self.renderer, pixels, self.size);",
            "self.display.set_damage(render(&self.renderer, pixels, self.size));"),
           ("size: PhysicalWindowSize,\n) {",
            "size: PhysicalWindowSize,\n) -> i_slint_renderer_software::PhysicalRegion {"),
           ("renderer.render(buffer, stride);", "renderer.render(buffer, stride)"))
    fb = kms / "display/swdisplay/linuxfb.rs"
    text = fb.read_text("utf8")
    start = text.index("    fn copy_to_framebuffer(&self) {")
    end = text.index("\n}\n\nimpl super::SoftwareBufferDisplay", start)
    change(fb,
           ("    first_frame: Cell<bool>,", """    first_frame: Cell<bool>,
    damage: RefCell<Option<i_slint_renderer_software::PhysicalRegion>>,"""),
           ("first_frame: Cell::new(true),", "first_frame: Cell::new(true), damage: RefCell::new(None),"),
           (text[start:end], """    fn copy_to_framebuffer(&self, first: bool) {
        let damage = self.damage.take();
        let rects = damage.iter().flat_map(|d| d.iter())
            .map(|(p, s)| (p.x, p.y, s.width, s.height));
        crate::fb_damage::present(&self.back_buffer.borrow(), &mut self.fb.borrow_mut(),
            self.line_length as usize, self.bpp as usize, self.height as usize,
            first || damage.is_none(), rects);
    }"""),
           ("impl super::SoftwareBufferDisplay for LinuxFBDisplay {", """impl super::SoftwareBufferDisplay for LinuxFBDisplay {
    fn set_damage(&self, area: i_slint_renderer_software::PhysicalRegion) {
        self.damage.replace(Some(area));
    }"""),
           ("self.first_frame.set(false);", "self.damage.take();"),
           ("self.copy_to_framebuffer();", """self.copy_to_framebuffer(age == 0);
        self.first_frame.set(false);"""))

    # Coalesce relative motion *after* every sample has applied acceleration
    # and edge clamping. The calloop deadline delivers the last position even
    # if the mouse stops. All ordering boundaries flush synchronously.
    handler = kms / "calloop_backend/input.rs"
    delivery = """let event = WindowEvent::PointerMoved { position: mouse_pos };
                            window.dispatch_event_with_result(event).map_err(Self::Error::other)?;
                        }
                        input::event::PointerEvent::MotionAbsolute"""
    change(handler,
           # XKB reports ISO_Left_Tab when Shift is held. Slint tracks
           # modifiers separately, so both directions need the same base key.
           ("let sym = xkb_key_state.key_get_one_sym(key_code);", """let sym = match xkb_key_state.key_get_one_sym(key_code) {
                        xkb::Keysym::ISO_Left_Tab => xkb::Keysym::Tab,
                        xkb::Keysym::KP_Enter => xkb::Keysym::Return,
                        other => other,
                    };"""),
           ("let mouse_pos = self.mouse_pos.unwrap_or_default();", """let mouse_pos = self.mouse_pos.unwrap_or(LogicalPosition {
                                x: screen_size.width / 2., y: screen_size.height / 2.,
                            });"""),
           (".clamp(0., screen_size.width);",
            ".clamp(0., (screen_size.width - 1. / window.scale_factor()).max(0.));"),
           (".clamp(0., screen_size.height);",
            ".clamp(0., (screen_size.height - 1. / window.scale_factor()).max(0.));"),
           ("    mouse_pos: Option<LogicalPosition>,\n    /// Last known",
            """    pointer: &'a RefCell<crate::pointer_batch::PointerBatch<LogicalPosition>>,
    mouse_pos: Option<LogicalPosition>,
    /// Last known"""),
           ("        event_loop_handle: &calloop::LoopHandle<'a, T>,", """        event_loop_handle: &calloop::LoopHandle<'a, T>,
        pointer: &'a RefCell<crate::pointer_batch::PointerBatch<LogicalPosition>>,"""),
           ("            mouse_pos: None,", "            mouse_pos: None, pointer,"),
           ("            match event {\n                input::Event::Pointer(pointer_event)", """            if !matches!(&event, input::Event::Pointer(input::event::PointerEvent::Motion(_))) {
                let pending = self.pointer.borrow_mut().flush();
                if let Some(position) = pending {
                    window.dispatch_event_with_result(WindowEvent::PointerMoved { position })
                        .map_err(Self::Error::other)?;
                }
            }
            match event {
                input::Event::Pointer(pointer_event)"""),
           (delivery, """self.pointer.borrow_mut().push(mouse_pos);
                        }
                        input::event::PointerEvent::MotionAbsolute"""))
    change(kms / "calloop_backend.rs",
           ("        let mut event_loop: EventLoop<LoopData> =", """        let pointer = RefCell::new(crate::pointer_batch::PointerBatch::new());
        let mut event_loop: EventLoop<LoopData> ="""),
           ("        input::LibInputHandler::init(\n            &self.window,\n            &event_loop.handle(),",
            """        input::LibInputHandler::init(
            &self.window,
            &event_loop.handle(),
            &pointer,"""),
           ("                    adapter.clone().render_if_needed()?;", """                    let pending = pointer.borrow_mut().poll(std::time::Instant::now());
                    if let Some(position) = pending {
                        i_slint_core::window::WindowAdapter::window(adapter.as_ref())
                            .dispatch_event_with_result(i_slint_core::platform::WindowEvent::PointerMoved { position })?;
                    }
                    adapter.clone().render_if_needed()?;"""),
           ("let next_timeout = ctx.duration_until_next_timer_update();",
            """let next_timeout = pointer.borrow().timeout(
                    std::time::Instant::now(), ctx.duration_until_next_timer_update());"""))


def prepare(archive, output):
    if hashlib.sha256(archive.read_bytes()).hexdigest() != SHA256:
        raise ValueError("Expected the unmodified Slint 1.19.1b1 PyPI source archive")
    output.mkdir(parents=True)
    with tarfile.open(archive, "r:gz") as tar:
        tar.extractall(output, filter="data")
    src = output / SOURCE
    change(src / "api/python/slint/Cargo.toml",
           ('features = ["backend-default", "renderer-femtovg", "renderer-software", "accessibility", "compat-1-18", "system-tray",',
            'features = ["renderer-software", "compat-1-18",'))
    patch_linuxkms(src / "internal/backends/linuxkms")
    return src


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sdist", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--prepare-only", action="store_true")
    parser.add_argument("--binary", type=Path, help="Use an already cross-built library from this patched tree")
    args = parser.parse_args()
    tree = prepare(args.sdist, args.output)
    if args.prepare_only:
        raise SystemExit()
    binary = args.binary
    if binary is None:
        subprocess.run(["cargo", "build", "--release", "-p", "slint-python", "--no-default-features",
                        "--features", FEATURES], cwd=tree, check=True)
        binary = tree / "target/release/libslint_python.so"
    dest = args.output / "pointer/slint"
    dest.mkdir(parents=True)
    for name in GLUE:
        shutil.copyfile(tree / "slint" / name, dest / name)
    shutil.copyfile(binary, dest / "slint.abi3.so")
    print(f"LinuxFB runtime ready in {dest.parent}")
