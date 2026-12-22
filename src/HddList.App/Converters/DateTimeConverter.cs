using System.Globalization;
using System.Windows.Data;

namespace HddList.App.Converters;

public sealed class DateTimeConverter : IValueConverter
{
    public object Convert(
        object value,
        Type targetType,
        object parameter,
        CultureInfo culture)
    {
        return value is DateTimeOffset date
            ? date.ToLocalTime().ToString("dd.MM.yyyy HH:mm", culture)
            : "—";
    }

    public object ConvertBack(
        object value,
        Type targetType,
        object parameter,
        CultureInfo culture) =>
        throw new NotSupportedException();
}
