import XCTest

extension XCUIApplication {
    func tapPickerImage(_ image: XCUIElement) {
        let frame = image.frame
        coordinate(withNormalizedOffset: .zero).withOffset(CGVector(dx: frame.midX, dy: frame.midY)).tap()
    }

    var pickerVideos: XCUIElementQuery {
        images.matching(NSPredicate(format: "label BEGINSWITH 'Video,'"))
    }
}
