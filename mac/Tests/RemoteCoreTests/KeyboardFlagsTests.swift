import XCTest
@testable import RemoteCore

final class KeyboardFlagsTests: XCTestCase {
    func testSpaceShortcutMatchesLiveMacBinding() {
        XCTAssertEqual(remoteKeyboardFlags(for: 124, modifiers: 0x40000), 0x840000)
        XCTAssertEqual(remoteKeyboardFlags(for: 123, modifiers: 0x40000), 0x840000)
    }
    func testAllArrowsCarryFunctionBitWithoutLosingModifiers() {
        for code: UInt16 in 123...126 {
            XCTAssertEqual(remoteKeyboardFlags(for: code, modifiers: 0x120000), 0x920000)
        }
    }
    func testOrdinaryKeysAndControlReleaseRemainUnchanged() {
        XCTAssertEqual(remoteKeyboardFlags(for: 0, modifiers: 0x100000), 0x100000)
        XCTAssertEqual(remoteKeyboardFlags(for: 59, modifiers: 0), 0)
    }
}
