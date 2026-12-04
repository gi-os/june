import Foundation
import Testing
@testable import June

/// The question before an undo that takes something away never has two buttons named alike (issue 691).
struct UndoWordsTests {
    private func words(_ text: String) -> Set<String> {
        Set(text.lowercased().split(whereSeparator: { !$0.isLetter }).map(String.init))
    }

    @Test func aReminderIsCancelledSoTheOtherButtonKeepsIt() {
        let undo = Activity.Undo(label: "Cancel")
        #expect(undo.isDestructive)
        #expect(undo.closingLabel == "Keep it")
    }

    @Test func theOtherUndoWordsKeepTheCancelButton() {
        for label in ["Remove", "Forget", "Delete", "Disconnect", "Discard", "Put back", "Roll back"] {
            #expect(Activity.Undo(label: label).closingLabel == "Cancel", "\(label)")
        }
    }

    @Test func theTwoButtonsNeverShareAWord() {
        for label in ["Cancel", "cancel", "Cancel reminder", "CANCEL", "Remove", "Forget", "Delete", "Disconnect", "Discard", "Put back"] {
            let undo = Activity.Undo(label: label)
            #expect(words(undo.label).isDisjoint(with: words(undo.closingLabel)), "\(label) and \(undo.closingLabel)")
        }
    }
}
