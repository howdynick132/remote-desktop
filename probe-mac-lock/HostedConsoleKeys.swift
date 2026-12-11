import CoreGraphics
import Foundation

let environment = ProcessInfo.processInfo.environment
guard environment["GITHUB_ACTIONS"] == "true", environment["RD_QA_DISPOSABLE"] == "github-hosted",
      environment["RUNNER_OS"] == "macOS", let action = CommandLine.arguments.dropFirst().first,
      CGPreflightPostEventAccess(), let source = CGEventSource(stateID: .hidSystemState) else {
    fputs("No authorized disposable hosted console keyboard.\n", stderr)
    exit(1)
}

func key(_ code: CGKeyCode, flags: CGEventFlags = []) {
    for down in [true, false] {
        if let event = CGEvent(keyboardEventSource: source, virtualKey: code, keyDown: down) {
            event.flags = flags
            event.post(tap: .cghidEventTap)
        }
    }
    Thread.sleep(forTimeInterval: 0.045)
}

switch action {
case "preflight":
    break
case "lock":
    key(12, flags: [.maskControl, .maskCommand])
case "wake":
    key(49)
case "unlock":
    let keys: [Character: CGKeyCode] = ["a":0,"s":1,"d":2,"f":3,"h":4,"g":5,"z":6,"x":7,
        "c":8,"v":9,"b":11,"q":12,"w":13,"e":14,"r":15,"y":16,"t":17,"1":18,"2":19,"3":20,
        "4":21,"6":22,"5":23,"9":25,"7":26,"8":28,"0":29,"o":31,"u":32,"i":34,"p":35,
        "l":37,"j":38,"k":40,"n":45,"m":46]
    guard let path = environment["RD_QA_HOSTED_LOGIN_FILE"],
          let credential = try? String(contentsOfFile:path,encoding:.utf8), credential.count >= 16,
          credential.allSatisfy({ keys[$0] != nil }) else {
        fputs("Disposable login input is not available.\n",stderr)
        exit(1)
    }
    key(51)
    for character in credential {
        key(keys[character]!)
    }
    key(36)
default:
    exit(1)
}
