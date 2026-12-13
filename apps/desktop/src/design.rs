use cu_brief_desktop::preferences::{
    rgb, Dates, Density, Device, Ink, Palette, Preferences, Typeface,
};
use iced::{Color, Font, Padding};
#[derive(Clone, Copy)]
pub struct Ui {
    pub bg: Color,
    pub surface: Color,
    pub raised: Color,
    pub border: Color,
    pub text: Color,
    pub muted: Color,
    pub accent: Color,
    pub success: Color,
    pub error: Color,
    pub warning: Color,
    pub tint: Color,
    pub accent_edge: Color,
    pub device: Device,
    pub dates: Dates,
    pub metadata: bool,
    pub concise: bool,
    pub tight: bool,
    pub short_labels: bool,
    pub title_size: u16,
    pub course_color: Option<Color>,
}
pub fn color(n: u32) -> Color {
    Color::from_rgb8((n >> 16) as u8, (n >> 8) as u8, n as u8)
}
pub fn hex(c: Color) -> String {
    let [r, g, b, _] = c.into_rgba8();
    format!("#{r:02X}{g:02X}{b:02X}")
}
pub fn blend(a: Color, b: Color, f: f32) -> Color {
    Color::from_rgb(
        a.r * (1. - f) + b.r * f,
        a.g * (1. - f) + b.g * f,
        a.b * (1. - f) + b.b * f,
    )
}
pub fn contrast(a: Color, b: Color) -> f32 {
    fn lum(c: Color) -> f32 {
        let [r, g, b, _] = c.into_linear();
        0.2126 * r + 0.7152 * g + 0.0722 * b
    }
    let (a, b) = (lum(a), lum(b));
    (a.max(b) + 0.05) / (a.min(b) + 0.05)
}
// Iced’s generic SansSerif resolves to its own bundled face on Linux.
// Resolve the system sans-serif alias once. No installed-font inventory is needed.
#[cfg(target_os = "linux")]
fn linux_system_family() -> Option<String> {
    let matched = std::process::Command::new("fc-match")
        .args(["-f", "%{family[0]}\n%{lang}", "sans-serif:lang=ru"])
        .output()
        .ok()?;
    if !matched.status.success() {
        return None;
    }
    let output = String::from_utf8(matched.stdout).ok()?;
    let (family, languages) = output.split_once('\n')?;
    let supports = |lang: &str| languages.split('|').any(|l| l == lang);
    (!family.is_empty() && supports("ru") && supports("en")).then(|| family.to_owned())
}
fn system_font() -> Font {
    #[cfg(target_os = "linux")]
    {
        static FAMILY: std::sync::OnceLock<String> = std::sync::OnceLock::new();
        return Font::with_name(
            FAMILY.get_or_init(|| linux_system_family().unwrap_or_else(|| "Inter".into())),
        );
    }
    #[cfg(target_os = "macos")]
    return Font::with_name("Helvetica Neue");
    #[cfg(target_os = "windows")]
    return Font::with_name("Segoe UI");
    #[cfg(not(any(target_os = "linux", target_os = "macos", target_os = "windows")))]
    Font::DEFAULT
}

impl Ui {
    pub fn new(p: &Preferences, system_dark: bool) -> Self {
        let a = &p.appearance;
        let dark = a.is_dark(system_dark);
        let high = a.high_contrast;
        let base = match (dark, high) {
            (true, false) => [0x0e1318, 0x151d26, 0xebeff4, 0xa2afbd, 0x677a89],
            (false, false) => [0xf7f8fa, 0xffffff, 0x182431, 0x495b6b, 0x798692],
            (true, true) => [0x070b10, 0x101820, 0xffffff, 0xd1dce5, 0x8192a3],
            (false, true) => [0xffffff, 0xf5f6f7, 0x0b1720, 0x32424e, 0x47586a],
        };
        let accent = match (a.palette, dark) {
            (Palette::Amber, true) => 0xf3af55,
            (Palette::Amber, false) => 0x874400,
            (Palette::Sea, true) => 0x70d7cf,
            (Palette::Sea, false) => 0x006764,
            (Palette::Iris, true) => 0xc4b3ff,
            (Palette::Iris, false) => 0x64449c,
        };
        let get = |key, default| color(a.colors(dark).get(key).and_then(rgb).unwrap_or(default));
        let surfaces = match (a.palette, dark, high) {
            (Palette::Sea, true, false) => (0x0d1619, 0x142427),
            (Palette::Sea, false, false) => (0xf3f9f8, 0xffffff),
            (Palette::Iris, true, false) => (0x14131c, 0x201e2b),
            (Palette::Iris, false, false) => (0xf9f7fc, 0xffffff),
            _ => (base[0], base[1]),
        };
        let bg = get(Ink::Background, surfaces.0);
        let surface = get(Ink::Surface, surfaces.1);
        let text = get(Ink::Primary, base[2]);
        let accent = get(Ink::Accent, accent);
        Self {
            bg,
            surface,
            text,
            accent,
            muted: get(Ink::Secondary, base[3]),
            border: get(Ink::Border, base[4]),
            raised: blend(surface, text, 0.07),
            tint: blend(bg, accent, if dark { 0.12 } else { 0.09 }),
            accent_edge: blend(bg, accent, 0.65),
            warning: color(if dark { 0xffce81 } else { 0x805000 }),
            success: color(if dark { 0xaad7a8 } else { 0x22683e }),
            error: color(if dark { 0xffa497 } else { 0x9e2737 }),
            device: p.device,
            dates: p.dates,
            metadata: p.dashboard.metadata,
            concise: p.dashboard.concise,
            tight: false,
            short_labels: false,
            title_size: 34,
            course_color: None,
        }
    }
    pub fn ink(self, k: Ink) -> Color {
        match k {
            Ink::Background => self.bg,
            Ink::Surface => self.surface,
            Ink::Primary => self.text,
            Ink::Secondary => self.muted,
            Ink::Border => self.border,
            Ink::Accent => self.accent,
        }
    }
    pub fn font(self) -> Font {
        match self.device.font {
            Typeface::Inter => Font::with_name("Inter"),
            Typeface::System => system_font(),
            Typeface::Serif => Font::with_name("Liberation Serif"),
        }
    }
    pub fn size(self, n: u16) -> f32 {
        f32::from(n) * f32::from(self.device.text) / 100.
    }
    pub fn at_width(mut self, width: f32) -> Self {
        // Iced already applies the interface scale. Compare the remaining
        // logical width to text units without scaling the controls again.
        let available = width / self.size(1);
        self.tight = available < 350.;
        self.short_labels = available < 235.;
        self.title_size = match available as u32 {
            0..=115 => 14,
            116..=159 => 16,
            160..=209 => 19,
            210..=269 => 23,
            270..=349 => 27,
            _ => 34,
        };
        self
    }

    pub fn insets(self, width: f32) -> Padding {
        if self.short_labels {
            // The scroll thumb overlays the final ten logical pixels.
            Padding {
                top: 8.,
                bottom: 8.,
                left: 6.,
                right: 12.,
            }
        } else if width < 660. {
            [17, 14].into()
        } else {
            [24, 28].into()
        }
    }
    pub fn gap(self, n: f32) -> f32 {
        n * match self.device.density {
            Density::Compact => 0.75,
            Density::Normal => 1.,
            Density::Spacious => 1.3,
        }
    }
    pub fn pad(self, p: impl Into<Padding>) -> Padding {
        let p = p.into();
        Padding {
            top: self.gap(p.top),
            bottom: self.gap(p.bottom),
            left: self.gap(p.left),
            right: self.gap(p.right),
        }
    }
    pub fn theme(self) -> iced::Theme {
        use iced::theme::palette::{Extended, Pair};
        iced::Theme::custom_with_fn(
            "CU Brief".into(),
            iced::theme::Palette {
                background: self.bg,
                text: self.text,
                primary: self.accent,
                success: self.success,
                danger: self.error,
            },
            move |p| {
                let mut theme = Extended::generate(p);
                theme.background.base = Pair {
                    color: self.bg,
                    text: self.text,
                };
                theme.background.weak = Pair {
                    color: self.surface,
                    text: self.muted,
                };
                theme.background.strong = Pair {
                    color: self.border,
                    text: self.text,
                };
                theme.primary.weak = Pair {
                    color: self.tint,
                    text: self.accent,
                };
                theme.primary.strong = Pair {
                    color: self.accent_edge,
                    text: self.text,
                };
                theme.secondary.base = Pair {
                    color: self.raised,
                    text: self.text,
                };
                theme
            },
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use cu_brief_desktop::preferences::Mode;

    #[test]
    fn narrow_layout_uses_logical_width_and_preserves_user_font_scale() {
        let mut p = Preferences::default();
        p.device.scale = 200;
        p.device.text = 150;
        let ui = Ui::new(&p, true);
        // Iced already reports logical pixels after OS and UI scaling.
        let phone = ui.at_width(390. / 2.);
        assert!(phone.tight && phone.short_labels);
        assert_eq!(phone.size(16), 24.);
        assert!(phone.title_size <= 17);
        let small = ui.at_width(320. / 2.);
        assert!(small.title_size <= 15);
        assert!(small.insets(160.).right > 10.);
        assert!(160. - small.insets(160.).horizontal() >= 140.);
        let laptop = ui.at_width(1280. / 2.);
        assert!(!laptop.tight && !laptop.short_labels);
        assert_eq!(laptop.size(16), phone.size(16));
        let regular = Ui::new(&Preferences::default(), true).at_width(1280.);
        assert_eq!(regular.title_size, 34);
        assert!(!regular.tight && !regular.short_labels);
    }

    #[test]
    fn compact_date_keeps_the_day_and_localized_month() {
        use cu_brief_desktop::preferences::Language::{En, Ru};
        let d = chrono::NaiveDate::from_ymd_opt(2026, 12, 9).unwrap();
        assert_eq!(Ru.compact_date(d), "9 дек");
        assert_eq!(En.compact_date(d), "9 Dec");
        let may = chrono::NaiveDate::from_ymd_opt(2026, 5, 1).unwrap();
        assert_eq!(Ru.compact_date(may), "1 мая");
    }
    #[test]
    fn text_and_boundaries_meet_contrast_targets_in_every_preset() {
        let mut p = Preferences::default();
        for palette in [Palette::Amber, Palette::Sea, Palette::Iris] {
            for mode in [Mode::Dark, Mode::Light] {
                for high in [false, true] {
                    p.appearance.palette = palette;
                    p.appearance.mode = mode;
                    p.appearance.high_contrast = high;
                    let ui = Ui::new(&p, false);
                    // The native window itself supplies the page background and text.
                    let theme = ui.theme();
                    let window = theme.extended_palette().background.base;
                    assert_eq!(window.color, ui.bg);
                    assert_eq!(window.text, ui.text);
                    for surface in [ui.bg, ui.surface, ui.tint] {
                        for ink in [ui.text, ui.muted, ui.accent] {
                            assert!(
                                contrast(ink, surface) >= 4.5,
                                "{palette:?} {mode:?} {} on {}",
                                hex(ink),
                                hex(surface)
                            );
                        }
                    }
                    assert!(contrast(ui.border, ui.surface).min(contrast(ui.border, ui.bg)) >= 3.);
                }
            }
        }
    }
}
