import XCTest
@testable import RemoteCore
final class ProtocolTests: XCTestCase {
    func testFraming() {
        XCTAssertEqual(Array(framed(Data([2, 5, 7]))), [0, 0, 0, 3, 2, 5, 7])
    }
    func testJSONKind() throws {
        let packet = jsonPacket(["type": "status", "ready": false])
        XCTAssertEqual(packet.first, 1)
        let body = try JSONSerialization.jsonObject(with: packet.dropFirst()) as! [String: Any]
        XCTAssertEqual(body["ready"] as? Bool, false)
    }
}
