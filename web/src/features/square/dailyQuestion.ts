/** 以本地日历日期选题,同一天打开编辑页得到相同的问题。 */
const questions = [
  '今天哪件小事让你笑了？',
  '如果明天多出一小时，你想拿它做什么？',
  '最近听到哪首歌，让你想起一个地方？',
  '你住的城市里，哪条路最适合散步？',
  '最近学会了什么，想教给朋友？',
  '有哪道菜让你一吃就想起家？',
  '这个周末，你最想和朋友去做什么？',
  '你上一次为一件小事鼓起勇气是什么时候？',
  '最近拍的照片里，你最想分享哪一张？',
  '如果可以回到过去的一天，你会选哪一天？',
]

export function dailyQuestion(date = new Date()): string {
  const day = Date.UTC(date.getFullYear(), date.getMonth(), date.getDate()) / 86_400_000
  return questions[day % questions.length]
}
