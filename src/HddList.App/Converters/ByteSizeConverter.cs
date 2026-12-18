using System.Globalization;
using System.Windows.Data;

namespace HddList.App.Converters;

public sealed class ByteSizeConverter : IValueConverter
{
    private static readonly string[] Units = ["B", "KB", "MB", "GB", "TB", "PB"];

    public object Convert(
        object value,
        Type targetType,
        object parameter,
        CultureInfo culture)
    {
        if (value is null)
        {
            return string.Empty;
        }

        if (value is not long bytes)
        {
            return value.ToString() ?? string.Empty;
        }

        var amount = (double)bytes;
        var unit = 0;
        while (Math.Abs(amount) >= 1024 && unit < Units.Length - 1)
        {
            amount /= 1024;
            unit++;
        }

        return $"{amount.ToString(unit == 0 ? "0" : "0.##", culture)} {Units[unit]}";
    }

    public object ConvertBack(
        object value,
        Type targetType,
        object parameter,
        CultureInfo culture) =>
        throw new NotSupportedException();
}
