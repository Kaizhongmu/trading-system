import CoreGraphics
import Foundation
import ImageIO
import UniformTypeIdentifiers

/// Draw the research mark directly at each macOS icon size, without a window server.
@main
private enum Icon {
    private enum Failure: Error { case arguments, rendering, encoding }

    private static func color(_ hex: Int, _ alpha: CGFloat = 1) -> CGColor {
        CGColor(red: CGFloat((hex >> 16) & 255) / 255,
                green: CGFloat((hex >> 8) & 255) / 255,
                blue: CGFloat(hex & 255) / 255, alpha: alpha)
    }

    // The 824-point tile leaves room for its shadow on the 1024-point canvas.
    // Each corner eases into both edges, with the same curve rotated four times.
    private static func tile() -> CGPath {
        let path = CGMutablePath()
        path.move(to: CGPoint(x: -130, y: -412))
        for i in 0..<4 {
            let turn = CGAffineTransform(rotationAngle: CGFloat(i) * .pi / 2)
            path.addLine(to: CGPoint(x: 130, y: -412), transform: turn)
            path.addCurve(to: CGPoint(x: 354, y: -354),
                          control1: CGPoint(x: 256, y: -412),
                          control2: CGPoint(x: 310, y: -398), transform: turn)
            path.addCurve(to: CGPoint(x: 412, y: -130),
                          control1: CGPoint(x: 398, y: -310),
                          control2: CGPoint(x: 412, y: -256), transform: turn)
        }
        path.closeSubpath()
        return path
    }

    // Same three sloping tops as the 32-point SVG. Align verticals and bases
    // to actual pixels so that the smallest Finder sizes retain visible gaps.
    private static func mark(scale: CGFloat) -> CGPath {
        let path = CGMutablePath()
        func snap(_ x: CGFloat) -> CGFloat { (x * scale).rounded() / scale }
        let base = snap(206)
        for (x, y) in [(-9, 1), (-2, -5), (5, -1)] {
            let left = snap(CGFloat(x) * 25.75)
            let right = snap(CGFloat(x + 4) * 25.75)
            let top = snap(CGFloat(y - 4) * 25.75)
            path.move(to: CGPoint(x: left, y: top + right - left))
            path.addLine(to: CGPoint(x: right, y: top))
            path.addLine(to: CGPoint(x: right, y: base))
            path.addLine(to: CGPoint(x: left, y: base))
            path.closeSubpath()
        }
        return path
    }

    private static func render(_ pixels: Int) throws -> CGImage {
        guard let rgb = CGColorSpace(name: CGColorSpace.sRGB),
              let c = CGContext(data: nil, width: pixels, height: pixels,
                                bitsPerComponent: 8, bytesPerRow: 0, space: rgb,
                                bitmapInfo: CGImageAlphaInfo.premultipliedLast.rawValue),
              let blue = CGGradient(colorsSpace: rgb, colors: [
                color(0x65baff), color(0x377bff), color(0x1446c5)
              ] as CFArray, locations: nil) else { throw Failure.rendering }
        let scale = CGFloat(pixels) / 1024
        c.translateBy(x: CGFloat(pixels) / 2, y: CGFloat(pixels) / 2)
        c.scaleBy(x: scale, y: -scale)

        let plate = tile()
        c.saveGState()
        c.setShadow(offset: CGSize(width: 0, height: -14 * scale),
                    blur: 30 * scale, color: color(0x081630, 0.32))
        c.addPath(plate)
        c.setFillColor(color(0x2156d9))
        c.fillPath()
        c.restoreGState()
        c.addPath(plate)
        c.clip()
        c.drawLinearGradient(blue, start: CGPoint(x: -135, y: -412),
                             end: CGPoint(x: 135, y: 412),
                             options: [.drawsBeforeStartLocation, .drawsAfterEndLocation])
        if pixels >= 128 {
            c.addPath(plate)
            c.setLineWidth(6)
            c.setStrokeColor(color(0xffffff, 0.26))
            c.strokePath()
            c.setShadow(offset: CGSize(width: 0, height: -9 * scale),
                        blur: 14 * scale, color: color(0x00258b, 0.35))
        }
        c.addPath(mark(scale: scale))
        c.setFillColor(color(0xffffff))
        c.fillPath()
        guard let image = c.makeImage() else { throw Failure.rendering }
        return image
    }

    static func main() {
        do {
            guard CommandLine.arguments.count == 2 else { throw Failure.arguments }
            let folder = URL(fileURLWithPath: CommandLine.arguments[1], isDirectory: true)
            guard folder.pathExtension == "iconset" else { throw Failure.arguments }
            try FileManager.default.createDirectory(at: folder, withIntermediateDirectories: false)
            for size in [16, 32, 128, 256, 512] {
                for scale in [1, 2] {
                    let suffix = scale == 2 ? "@2x" : ""
                    let file = folder.appendingPathComponent("icon_\(size)x\(size)\(suffix).png")
                    guard let output = CGImageDestinationCreateWithURL(
                        file as CFURL, UTType.png.identifier as CFString, 1, nil
                    ) else { throw Failure.encoding }
                    CGImageDestinationAddImage(output, try render(size * scale), nil)
                    guard CGImageDestinationFinalize(output) else { throw Failure.encoding }
                }
            }
        } catch {
            FileHandle.standardError.write(Data("ICON_BUILD_FAILED\n".utf8))
            exit(1)
        }
    }
}
