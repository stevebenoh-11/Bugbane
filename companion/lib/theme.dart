// The companion's one theme, built from DESIGN.md ("The Night-Shift Console", derived from the
// React dashboard's dashboard/src/index.css). Every colour and text role a widget uses comes from
// here: the Material ColorScheme for stock widgets, and `SentinelTokens` (a ThemeExtension) for the
// status vocabulary and type roles. Widgets never hard-code a colour; read `context.tokens`.
import 'package:flutter/material.dart';

/// Bundled families (pubspec.yaml, OFL; docs/DISCLOSURE.md). Roboto stays bundled only as the web
/// engine's fallback face so it never reaches for a CDN; no text is set in it.
const String uiFont = 'Inter';
const String monoFont = 'JetBrainsMono';

const _tabular = [FontFeature.tabularFigures()];

/// DESIGN.md tokens plus the companion's type roles.
@immutable
class SentinelTokens extends ThemeExtension<SentinelTokens> {
  const SentinelTokens({
    required this.floor,
    required this.slate,
    required this.raised,
    required this.hairline,
    required this.text,
    required this.muted,
    required this.accent,
    required this.ok,
    required this.warn,
    required this.bad,
    required this.sevCritical,
    required this.sevHigh,
    required this.sevMedium,
    required this.sevLow,
    required this.study,
    required this.inkOnBlue,
    required this.inkOnGreen,
    required this.inkOnAmber,
  });

  // Neutrals: Midnight Floor, Console Slate, Raised Slate, Hairline, Readout White, Dim Label.
  final Color floor, slate, raised, hairline, text, muted;
  // Signal Blue (act / current) and the status scale: All-Clear, Standby, Alarm.
  final Color accent, ok, warn, bad;
  // Severity scale (badges only) and the PDSA "Study" tag.
  final Color sevCritical, sevHigh, sevMedium, sevLow, study;
  // Text on a solid fill of blue, green or amber.
  final Color inkOnBlue, inkOnGreen, inkOnAmber;

  static const night = SentinelTokens(
    floor: Color(0xFF0B0F17),
    slate: Color(0xFF121826),
    raised: Color(0xFF182033),
    hairline: Color(0xFF243049),
    text: Color(0xFFDBE3F0),
    muted: Color(0xFF8592A8),
    accent: Color(0xFF4C9EFF),
    ok: Color(0xFF2FBF71),
    warn: Color(0xFFE8A93A),
    bad: Color(0xFFEF4F5F),
    sevCritical: Color(0xFFEF4F5F),
    sevHigh: Color(0xFFF0803C),
    sevMedium: Color(0xFFE8C23A),
    sevLow: Color(0xFF5AA9E6),
    study: Color(0xFFB392F0),
    inkOnBlue: Color(0xFF06101F),
    inkOnGreen: Color(0xFF04140B),
    inkOnAmber: Color(0xFF1A1204),
  );

  // ---- semantic lookups (one vocabulary for every screen, same as the dashboard) ----

  /// Severity: critical / high / medium / low; anomaly severities warning -> medium, info -> low.
  Color severity(String s) => switch (s) {
        'critical' => sevCritical,
        'high' => sevHigh,
        'medium' || 'warning' => sevMedium,
        'low' || 'info' => sevLow,
        _ => muted,
      };

  /// Incident state: open / waiting on a human = amber, working = blue, resolved = green.
  Color state(String s) => switch (s) {
        'RESOLVED' => ok,
        'ESCALATED' || 'FAILED' => bad,
        'OPEN' || 'AWAITING_APPROVAL' => warn,
        'CLOSED' => muted,
        _ => accent,
      };

  /// Component / service health: ok, degraded, down.
  Color health(String s) => switch (s) {
        'ok' || 'healthy' || 'ready' => ok,
        'degraded' || 'learning' => warn,
        'down' || 'error' => bad,
        _ => muted,
      };

  /// Risk tier: T1 runs automatically, T2 needs a person, T3 is forbidden.
  Color tier(String t) => switch (t) {
        'T1' => ok,
        'T2' => warn,
        'T3' => bad,
        _ => muted,
      };

  Color pdsa(String stage) => switch (stage) {
        'Plan' => accent,
        'Do' => warn,
        'Study' => study,
        _ => ok,
      };

  Color action(String state) => switch (state) {
        'succeeded' => ok,
        'failed' || 'denied' => bad,
        'executing' || 'pending' || 'undone' => warn,
        _ => muted,
      };

  // ---- type roles (Inter for UI, JetBrains Mono for identifiers and catalog calls) ----

  /// Incident / screen title.
  TextStyle get headline => TextStyle(
      fontFamily: uiFont, fontSize: 20, fontWeight: FontWeight.w600, height: 1.3, letterSpacing: -0.2, color: text);

  /// Card and action headline.
  TextStyle get title => TextStyle(
      fontFamily: uiFont, fontSize: 16, fontWeight: FontWeight.w600, height: 1.35, letterSpacing: -0.1, color: text);

  /// Running text (15 px on a phone, light-on-dark gets a touch more leading).
  TextStyle get body => TextStyle(fontFamily: uiFont, fontSize: 15, fontWeight: FontWeight.w400, height: 1.5, color: text);

  /// Metadata and secondary lines.
  TextStyle get small => TextStyle(
      fontFamily: uiFont, fontSize: 13, fontWeight: FontWeight.w400, height: 1.4, color: muted, fontFeatures: _tabular);

  /// Quiet uppercase frame label (section headings, fact labels).
  TextStyle get label => TextStyle(
      fontFamily: uiFont, fontSize: 11, fontWeight: FontWeight.w600, height: 1.3, letterSpacing: 0.8, color: muted);

  /// Live numbers (priority, countdown, confidence).
  TextStyle get metric => TextStyle(
      fontFamily: uiFont, fontSize: 22, fontWeight: FontWeight.w600, height: 1.1, color: text, fontFeatures: _tabular);

  /// Identifiers, catalog calls, evidence references.
  TextStyle get mono => TextStyle(
      fontFamily: monoFont, fontSize: 13, fontWeight: FontWeight.w500, height: 1.4, color: text, fontFeatures: _tabular);

  @override
  SentinelTokens copyWith() => this;

  @override
  SentinelTokens lerp(ThemeExtension<SentinelTokens>? other, double t) => this;
}

extension SentinelThemeContext on BuildContext {
  SentinelTokens get tokens => Theme.of(this).extension<SentinelTokens>() ?? SentinelTokens.night;

  /// True when the platform asks for reduced motion: animations then jump to their end state.
  bool get reduceMotion => MediaQuery.maybeDisableAnimationsOf(this) ?? false;
}

/// Spacing scale (4-based, DESIGN.md: 4 · 8 · 12 · 16 · 20, plus 24/32 for screen gutters on a phone).
abstract final class Space {
  static const double xs = 4, sm = 8, md = 12, lg = 16, xl = 20, xxl = 24, page = 16;
}

/// Radius ladder (DESIGN.md Shapes): tag 4, control 6, panel 8, sheet 12, pill.
abstract final class Corners {
  static const tag = Radius.circular(4);
  static const control = Radius.circular(6);
  static const panel = Radius.circular(8);
  static const sheet = Radius.circular(12);
}

ThemeData sentinelTheme() {
  const t = SentinelTokens.night;
  const scheme = ColorScheme(
    brightness: Brightness.dark,
    primary: Color(0xFF4C9EFF),
    onPrimary: Color(0xFF06101F),
    primaryContainer: Color(0xFF182033),
    onPrimaryContainer: Color(0xFFDBE3F0),
    secondary: Color(0xFF2FBF71),
    onSecondary: Color(0xFF04140B),
    tertiary: Color(0xFFE8A93A),
    onTertiary: Color(0xFF1A1204),
    error: Color(0xFFEF4F5F),
    onError: Color(0xFF0B0F17),
    surface: Color(0xFF121826),
    onSurface: Color(0xFFDBE3F0),
    onSurfaceVariant: Color(0xFF8592A8),
    surfaceContainerLowest: Color(0xFF0B0F17),
    surfaceContainerLow: Color(0xFF121826),
    surfaceContainer: Color(0xFF121826),
    surfaceContainerHigh: Color(0xFF182033),
    surfaceContainerHighest: Color(0xFF182033),
    outline: Color(0xFF243049),
    outlineVariant: Color(0xFF243049),
    inverseSurface: Color(0xFFDBE3F0),
    onInverseSurface: Color(0xFF0B0F17),
    inversePrimary: Color(0xFF06101F),
    shadow: Color(0xFF000000),
    scrim: Color(0xFF000000),
    surfaceTint: Color(0x00000000),
  );

  final base = ThemeData(
    useMaterial3: true,
    brightness: Brightness.dark,
    colorScheme: scheme,
    fontFamily: uiFont,
    scaffoldBackgroundColor: t.floor,
    canvasColor: t.floor,
    splashFactory: InkRipple.splashFactory,
    extensions: const [SentinelTokens.night],
  );

  const control = RoundedRectangleBorder(borderRadius: BorderRadius.all(Corners.control));
  final buttonText = TextStyle(fontFamily: uiFont, fontSize: 15, fontWeight: FontWeight.w600, letterSpacing: 0.1);
  const buttonSize = Size(64, 48); // 48 dp touch target

  OutlineInputBorder field(Color c, [double w = 1]) => OutlineInputBorder(
        borderRadius: const BorderRadius.all(Corners.control),
        borderSide: BorderSide(color: c, width: w),
      );

  return base.copyWith(
    textTheme: base.textTheme
        .copyWith(
          headlineSmall: t.headline,
          titleLarge: t.headline,
          titleMedium: t.title,
          titleSmall: t.title.copyWith(fontSize: 14),
          bodyLarge: t.body,
          bodyMedium: t.body,
          bodySmall: t.small,
          labelLarge: buttonText,
          labelMedium: t.small.copyWith(color: t.text),
          labelSmall: t.label,
        )
        .apply(fontFamily: uiFont),
    appBarTheme: AppBarTheme(
      backgroundColor: t.floor,
      foregroundColor: t.text,
      surfaceTintColor: Colors.transparent,
      elevation: 0,
      scrolledUnderElevation: 0,
      centerTitle: false,
      titleSpacing: Space.lg,
      titleTextStyle: t.headline.copyWith(fontSize: 18),
      shape: Border(bottom: BorderSide(color: t.hairline)),
    ),
    cardTheme: CardThemeData(
      color: t.slate,
      elevation: 0,
      margin: EdgeInsets.zero,
      surfaceTintColor: Colors.transparent,
      shape: RoundedRectangleBorder(
        borderRadius: const BorderRadius.all(Corners.panel),
        side: BorderSide(color: t.hairline),
      ),
    ),
    dividerTheme: DividerThemeData(color: t.hairline, thickness: 1, space: 1),
    filledButtonTheme: FilledButtonThemeData(
      style: FilledButton.styleFrom(
        backgroundColor: t.accent,
        foregroundColor: t.inkOnBlue,
        disabledBackgroundColor: t.raised,
        disabledForegroundColor: t.muted,
        minimumSize: buttonSize,
        padding: const EdgeInsets.symmetric(horizontal: Space.xl),
        shape: control,
        textStyle: buttonText,
      ),
    ),
    outlinedButtonTheme: OutlinedButtonThemeData(
      style: ButtonStyle(
        foregroundColor: WidgetStateProperty.resolveWith((s) => s.contains(WidgetState.disabled) ? t.muted : t.text),
        backgroundColor: WidgetStatePropertyAll(t.raised),
        side: WidgetStateProperty.resolveWith((s) => BorderSide(
            color: s.contains(WidgetState.focused) || s.contains(WidgetState.hovered) ? t.accent : t.hairline)),
        minimumSize: const WidgetStatePropertyAll(buttonSize),
        padding: const WidgetStatePropertyAll(EdgeInsets.symmetric(horizontal: Space.xl)),
        shape: const WidgetStatePropertyAll(control),
        textStyle: WidgetStatePropertyAll(buttonText),
      ),
    ),
    textButtonTheme: TextButtonThemeData(
      style: TextButton.styleFrom(
        foregroundColor: t.accent,
        minimumSize: const Size(48, 48),
        shape: control,
        textStyle: buttonText,
      ),
    ),
    iconButtonTheme: IconButtonThemeData(
      style: IconButton.styleFrom(foregroundColor: t.muted, minimumSize: const Size(48, 48)),
    ),
    inputDecorationTheme: InputDecorationTheme(
      filled: true,
      fillColor: t.floor,
      isDense: false,
      contentPadding: const EdgeInsets.symmetric(horizontal: Space.md, vertical: 14),
      labelStyle: t.small,
      floatingLabelStyle: t.small.copyWith(color: t.accent),
      hintStyle: t.small,
      helperStyle: t.small,
      errorStyle: t.small.copyWith(color: t.bad),
      counterStyle: t.small,
      border: field(t.hairline),
      enabledBorder: field(t.hairline),
      disabledBorder: field(t.hairline),
      focusedBorder: field(t.accent, 2),
      errorBorder: field(t.bad),
      focusedErrorBorder: field(t.bad, 2),
    ),
    textSelectionTheme: TextSelectionThemeData(
      cursorColor: t.accent,
      selectionColor: t.accent.withValues(alpha: 0.35),
      selectionHandleColor: t.accent,
    ),
    navigationBarTheme: NavigationBarThemeData(
      backgroundColor: t.slate,
      surfaceTintColor: Colors.transparent,
      elevation: 0,
      height: 64,
      indicatorColor: t.raised,
      indicatorShape: const RoundedRectangleBorder(borderRadius: BorderRadius.all(Corners.control)),
      iconTheme: WidgetStateProperty.resolveWith(
          (s) => IconThemeData(size: 22, color: s.contains(WidgetState.selected) ? t.accent : t.muted)),
      labelTextStyle: WidgetStateProperty.resolveWith((s) => t.small.copyWith(
          fontSize: 12,
          fontWeight: FontWeight.w600,
          color: s.contains(WidgetState.selected) ? t.text : t.muted)),
    ),
    navigationRailTheme: NavigationRailThemeData(
      backgroundColor: t.slate,
      indicatorColor: t.raised,
      indicatorShape: const RoundedRectangleBorder(borderRadius: BorderRadius.all(Corners.control)),
      selectedIconTheme: IconThemeData(color: t.accent, size: 22),
      unselectedIconTheme: IconThemeData(color: t.muted, size: 22),
      selectedLabelTextStyle: t.small.copyWith(fontSize: 12, fontWeight: FontWeight.w600, color: t.text),
      unselectedLabelTextStyle: t.small.copyWith(fontSize: 12, fontWeight: FontWeight.w600),
      labelType: NavigationRailLabelType.all,
    ),
    badgeTheme: BadgeThemeData(
      backgroundColor: t.warn,
      textColor: t.inkOnAmber,
      textStyle: TextStyle(fontFamily: uiFont, fontSize: 11, fontWeight: FontWeight.w700, fontFeatures: _tabular),
    ),
    bottomSheetTheme: BottomSheetThemeData(
      backgroundColor: t.slate,
      surfaceTintColor: Colors.transparent,
      modalBackgroundColor: t.slate,
      elevation: 0,
      showDragHandle: true,
      dragHandleColor: t.hairline,
      shape: RoundedRectangleBorder(
        borderRadius: const BorderRadius.vertical(top: Corners.sheet),
        side: BorderSide(color: t.hairline),
      ),
    ),
    snackBarTheme: SnackBarThemeData(
      backgroundColor: t.raised,
      contentTextStyle: t.body.copyWith(fontSize: 14),
      actionTextColor: t.accent,
      behavior: SnackBarBehavior.floating,
      elevation: 0,
      shape: RoundedRectangleBorder(
        borderRadius: const BorderRadius.all(Corners.panel),
        side: BorderSide(color: t.hairline),
      ),
    ),
    popupMenuTheme: PopupMenuThemeData(
      color: t.raised,
      surfaceTintColor: Colors.transparent,
      elevation: 0,
      textStyle: t.body,
      shape: RoundedRectangleBorder(
        borderRadius: const BorderRadius.all(Corners.panel),
        side: BorderSide(color: t.hairline),
      ),
    ),
    tooltipTheme: TooltipThemeData(
      decoration: BoxDecoration(
        color: t.raised,
        border: Border.all(color: t.hairline),
        borderRadius: const BorderRadius.all(Corners.control),
      ),
      textStyle: t.small.copyWith(color: t.text),
    ),
    progressIndicatorTheme: ProgressIndicatorThemeData(
      color: t.accent,
      linearTrackColor: t.raised,
      circularTrackColor: Colors.transparent,
      linearMinHeight: 6,
      borderRadius: const BorderRadius.all(Radius.circular(3)),
    ),
    listTileTheme: ListTileThemeData(
      iconColor: t.muted,
      textColor: t.text,
      titleTextStyle: t.body,
      subtitleTextStyle: t.small,
      contentPadding: const EdgeInsets.symmetric(horizontal: Space.lg),
    ),
  );
}
