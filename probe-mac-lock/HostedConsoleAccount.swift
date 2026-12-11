import Foundation
import OpenDirectory

let arguments = CommandLine.arguments
let environment = ProcessInfo.processInfo.environment
let files = FileManager.default
guard arguments.count == 3, getuid() == 0,
      environment["GITHUB_ACTIONS"] == "true", environment["RD_QA_DISPOSABLE"] == "github-hosted",
      environment["RUNNER_OS"] == "macOS", arguments[1].hasPrefix("runner"),
      let console = try? files.attributesOfItem(atPath: "/dev/console"),
      console[.ownerAccountName] as? String == arguments[1],
      let temp = environment["RUNNER_TEMP"],
      temp.hasPrefix("/Users/runner/work/"),
      let credentialURL = URL(string: "file://" + arguments[2])?.resolvingSymlinksInPath(),
      credentialURL.path.hasPrefix(URL(fileURLWithPath: temp).resolvingSymlinksInPath().path + "/rd-guest-preflight-"),
      let attributes = try? files.attributesOfItem(atPath: credentialURL.path),
      attributes[.ownerAccountName] as? String == arguments[1],
      attributes[.posixPermissions] as? Int == 0o600,
      let credential = try? String(contentsOf: credentialURL, encoding: .utf8),
      credential.count >= 16 else {
    exit(2)
}

do {
    let node = try ODNode(session: ODSession.default(), type: UInt32(kODNodeTypeLocalNodes))
    let record = try node.record(withRecordType: kODRecordTypeUsers, name: arguments[1], attributes: nil)
    try record.changePassword(nil, toPassword: credential)
    try record.verifyPassword(credential)
} catch {
    fputs("OpenDirectory account operation failed (code \((error as NSError).code)).\n", stderr)
    exit(3)
}
