import Foundation

/// The box of the pixels a rendered frame's proof is looking for, in whole pixels; `right` and `bottom` are the last
/// ink column and row. No ink leaves `left` at the width, `top` at the height and the other two at -1.
///
/// The caption alignment proofs read back full 1080x1920 frames in a debug build, where a plain subscript loop costs
/// about a second a frame on a hosted Mac (December 2026). This reads every pixel through a pointer and
/// skips a row only when its bytes equal the row above, which cannot change left, right or top.
struct InkBounds: Equatable {
    let left, right, top, bottom: Int

    init(rgba bytes: [UInt8], width: Int, height: Int, isInk: (_ red: UInt8, _ green: UInt8, _ blue: UInt8) -> Bool) {
        precondition(bytes.count == width * height * 4, "RGBA8 without row padding")
        var left = width, right = -1, top = height, bottom = -1
        bytes.withUnsafeBufferPointer { buffer in
            guard let base = buffer.baseAddress else { return }
            let rowBytes = width * 4
            var rowHasInk = false
            var row = 0
            while row < height {
                let start = base + row * rowBytes
                if row == 0 || memcmp(start, start - rowBytes, rowBytes) != 0 {
                    rowHasInk = false
                    var pixel = start
                    var column = 0
                    while column < width {
                        if isInk(pixel[0], pixel[1], pixel[2]) {
                            rowHasInk = true
                            if column < left { left = column }
                            if column > right { right = column }
                        }
                        pixel += 4
                        column += 1
                    }
                }
                if rowHasInk {
                    if row < top { top = row }
                    bottom = row
                }
                row += 1
            }
        }
        self.left = left; self.right = right; self.top = top; self.bottom = bottom
    }
}
