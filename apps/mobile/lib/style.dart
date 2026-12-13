import 'package:material_ui/material_ui.dart';

const ink = Color(0xff162d2b),
    pine = Color(0xff10564f),
    teal = Color(0xff087764);
const muted = Color(0xff596e6a),
    canvas = Color(0xfff4f7f5),
    line = Color(0xffe4ebe7),
    lime = Color(0xffdef5a7);
const amber = Color(0xff984416), pale = Color(0xffe5f4ec);
const cardRadius = BorderRadius.all(Radius.circular(20));
const panel = BoxDecoration(color: Colors.white, borderRadius: cardRadius);
TextStyle type(double size,
        {Color color = ink, FontWeight weight = FontWeight.w500}) =>
    TextStyle(fontSize: size, fontWeight: weight, color: color, height: 1.38);

class Brand extends StatelessWidget {
  final double size;
  const Brand({super.key, this.size = 34});
  @override
  Widget build(BuildContext context) => Container(
      height: size,
      width: size,
      decoration: BoxDecoration(
          color: pine, borderRadius: BorderRadius.circular(size * .29)),
      child: Icon(Icons.storefront_rounded, color: lime, size: size * .7));
}

class Tag extends StatelessWidget {
  final String text;
  final Color color, fill;
  const Tag(this.text, {super.key, this.color = teal, this.fill = pale});
  @override
  Widget build(BuildContext context) => Container(
      padding: const EdgeInsets.symmetric(horizontal: 8, vertical: 4),
      decoration:
          BoxDecoration(borderRadius: BorderRadius.circular(8), color: fill),
      child:
          Text(text, style: type(12, color: color, weight: FontWeight.w600)));
}

class FullButton extends StatelessWidget {
  final String label;
  final VoidCallback? onTap;
  const FullButton(this.label, this.onTap, {super.key});
  @override
  Widget build(BuildContext context) => SizedBox(
      width: double.infinity,
      child: FilledButton(
          onPressed: onTap,
          style: FilledButton.styleFrom(
              minimumSize: const Size(0, 52),
              backgroundColor: pine,
              shape: RoundedRectangleBorder(
                  borderRadius: BorderRadius.circular(15))),
          child: Text(label,
              style:
                  const TextStyle(fontSize: 16, fontWeight: FontWeight.bold))));
}

class SmallLink extends StatelessWidget {
  final String text;
  final VoidCallback onTap;
  const SmallLink(this.text, this.onTap, {super.key});
  @override
  Widget build(BuildContext context) => TextButton(
      onPressed: onTap,
      style: TextButton.styleFrom(
          foregroundColor: teal,
          padding: const EdgeInsets.symmetric(horizontal: 4)),
      child: Row(
          mainAxisSize: MainAxisSize.min,
          children: [Text(text), const Icon(Icons.chevron_right, size: 18)]));
}
