// Arrow keys carry the secondary-Fn bit in macOS symbolic hotkeys, even when
// the person did not physically hold Fn. Preserve it for synthetic input.
public func remoteKeyboardFlags(for code: UInt16, modifiers: UInt64) -> UInt64 {
    (123...126).contains(code) ? modifiers | 0x800000 : modifiers
}
