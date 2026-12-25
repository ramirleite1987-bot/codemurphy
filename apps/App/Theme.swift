import SwiftUI

/// Colours of the prototypes. Red only means failure; the accent marks the main action, links and the selection.
enum Theme {
    static let accent = Color(light: 0x6241F0, dark: 0xA493FF)
    static let onAccent = Color(light: 0xFFFFFF, dark: 0x17132B)
    static let failure = Color(light: 0xB3261E, dark: 0xFF8A80)
    static let fill = Color(light: 0xF3F3F5, dark: 0x2A2A31)
    static let barOK = Color(light: 0x8D89A3, dark: 0x7B7791)
    static let barOther = Color(light: 0xD6D4DF, dark: 0x403E4B)
    static let barFailed = Color(light: 0xCF372C, dark: 0xEA6257)
}

private extension Color {
    init(light: UInt32, dark: UInt32) {
        #if os(macOS)
        self.init(nsColor: NSColor(name: nil) { appearance in
            NSColor(hex: appearance.bestMatch(from: [.aqua, .darkAqua]) == .darkAqua ? dark : light)
        })
        #else
        self.init(uiColor: UIColor { UIColor(hex: $0.userInterfaceStyle == .dark ? dark : light) })
        #endif
    }
}

#if os(macOS)
private typealias PlatformColor = NSColor
#else
private typealias PlatformColor = UIColor
#endif

private extension PlatformColor {
    convenience init(hex: UInt32) {
        self.init(red: CGFloat(hex >> 16 & 0xFF) / 255, green: CGFloat(hex >> 8 & 0xFF) / 255,
                  blue: CGFloat(hex & 0xFF) / 255, alpha: 1)
    }
}
