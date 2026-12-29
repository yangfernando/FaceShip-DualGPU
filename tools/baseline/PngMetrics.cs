// CPU-only SDR captures. GDI+ decodes to straight BGRA8.
using System;
using System.Drawing;
using System.Drawing.Imaging;
using System.Runtime.InteropServices;

public static class PngMetrics
{
    static byte[] Read(string path, int width, int height)
    {
        using (var picture = new Bitmap(path, false))
        {
            if (picture.Width != width || picture.Height != height)
                throw new FormatException("Unexpected PNG dimensions");
            var bytes = new byte[checked(width * height * 4)];
            var data = picture.LockBits(new Rectangle(0, 0, width, height),
                ImageLockMode.ReadOnly, PixelFormat.Format32bppArgb);
            try
            {
                for (int y = 0; y < height; ++y)
                    Marshal.Copy(IntPtr.Add(data.Scan0, y * data.Stride), bytes, y * width * 4, width * 4);
            }
            finally { picture.UnlockBits(data); }
            return bytes;
        }
    }

    // Same tile alignment and weighting as sm64rt-mgpu/tools/validation/images.py.
    // Average RGB errors ignore alpha. Equality includes every channel.
    public static object Compare(string left, string right, int width, int height)
    {
        var a = Read(left, width, height);
        var b = Read(right, width, height);
        int area = width * height, changed = 0, rgb = 0, alpha = 0;
        long error = 0;
        double sum = 0;
        const double C1 = 2.55 * 2.55, C2 = 7.65 * 7.65;
        for (int y = 0; y < height; y += 8)
        for (int x = 0; x < width; x += 8)
        {
            int bottom = Math.Min(y + 8, height), end = Math.Min(x + 8, width);
            double n = (bottom - y) * (end - x);
            double sx = 0, sy = 0, sxx = 0, syy = 0, sxy = 0;
            for (int row = y; row < bottom; ++row)
            for (int col = x; col < end; ++col)
            {
                int i = 4 * (row * width + col);
                int delta = Math.Abs(a[i] - b[i]) + Math.Abs(a[i+1] - b[i+1]) + Math.Abs(a[i+2] - b[i+2]);
                bool da = a[i+3] != b[i+3];
                error += delta;
                if (delta > 0) ++rgb;
                if (da) ++alpha;
                if (delta > 0 || da) ++changed;
                double l = .2126 * a[i+2] + .7152 * a[i+1] + .0722 * a[i];
                double r = .2126 * b[i+2] + .7152 * b[i+1] + .0722 * b[i];
                sx += l; sy += r; sxx += l*l; syy += r*r; sxy += l*r;
            }
            double mx = sx / n, my = sy / n;
            double vx = Math.Max(0, sxx / n - mx * mx), vy = Math.Max(0, syy / n - my * my);
            double limit = Math.Sqrt(vx * vy);
            double cov = Math.Max(-limit, Math.Min(limit, sxy / n - mx * my));
            double score = (2 * mx * my + C1) * (2 * cov + C2)
                         / ((mx * mx + my * my + C1) * (vx + vy + C2));
            sum += n * Math.Max(-1, Math.Min(1, score));
        }
        return new {
            pixels = area, changed_pixels = changed, changed_rgb = rgb, changed_alpha = alpha,
            equal_rgba = changed == 0, mae_rgb8 = error / (3.0 * area),
            ssim = rgb == 0 ? 1.0 : sum / area
        };
    }
}
